"""Repeated front matter, parser properties, settings BOM, prompt signatures, and request files."""
import collections
from contextlib import chdir
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import random
import re
import runpy
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unicodedata
import unittest
from unittest.mock import Mock, patch

from v3_package_helpers import ROOT, isolated_env, patient_hook, temp_has_change_time
from v3_product_test import InstalledVault, VaultCase
import note_generator as gen

SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT / 'scripts') not in sys.path:
    sys.path.append(str(ROOT / 'scripts'))
import graf_kontrol as graf

import beyin_v3 as core
import beyin_v3 as runtime
import beyin_v3_bridge
import beyin_v3_chat_trace
import beyin_v3_compact as compact
import beyin_v3_companion
import beyin_v3_companion as companion
import beyin_v3_devices
import beyin_v3_hermes
import beyin_v3_hygiene
import beyin_v3_jev
import beyin_v3_jev_client
import beyin_v3_lint as lint
import beyin_v3_mutation
import beyin_v3_notes as notes
import beyin_v3_parallel
import beyin_v3_passage as passage
import beyin_v3_references as references
import beyin_v3_search as search
import beyin_v3_sync as sync
import beyin_v3_triage as triage



BODY = '\n# Threads\n\n## Active Threads\n### REPEATED_BODY_CANARY\nNext: adım.\n'
REPEATED = '---\ntitle: Konular\nmodified: 2026-12-01\ntags: [a]\nmodified: 2026-12-20\n---\n'

class ParserTest(unittest.TestCase):
    def refusal(self, text):
        with self.assertRaises(ValueError) as caught:
            sync.parse(text)
        return str(caught.exception)

    def test_the_lines_are_those_of_the_file(self):
        for text, again, first in ((REPEATED, 5, 3), ('\ufeff' + REPEATED.replace('\n', '\r\n'), 5, 3),
                                   ('---\n\n# not\na: 1\nb:\n  a: x\n\na:\n---\n', 8, 4),
                                   ('---\nmodified:\nmodified-at: 1\nmodified: 2\n---\n', 4, 2)):
            self.assertIn(f'line {again} repeats the field of line {first};', self.refusal(text + 'x'), text)

    def test_a_long_mapping_is_not_compared_pairwise(self):
        lines = '---\nfacts:\n' + ''.join(f'  alan{i}: {i}\n' for i in range(100)) + '  iş: açık\n'
        with patch.object(sync, '_nfc', wraps=sync._nfc) as normalize:
            self.assertEqual(sync.parse(lines + '---\n')[0]['facts']['iş'], 'açık')
        self.assertLess(normalize.call_count, 200)
        self.assertIn('line 104', self.refusal(lines + '  is\u0327: kapalı\n---\n'))

    def test_no_repeated_field_is_accepted(self):
        # The last value would turn a private note into an internal one, the first one a trusted one untrusted.
        for field, one, two in (('visibility', 'private', 'internal'), ('visibility', 'internal', 'private'),
                                ('trust', 'untrusted', 'trusted'), ('title', 'a', 'a')):
            with self.subTest(field=field, one=one):
                reason = self.refusal(f'---\n{field}: {one}\nx: 1\n{field}: {two}\n---\nbody')
                self.assertIn('line 4 repeats the field of line 2', reason)
                self.assertNotIn(field, reason)
                self.assertNotIn(one + ' ', reason)

class InstalledTest(InstalledVault):
    def setUp(self):
        super().setUp()
        [self.threads] = self.vault.glob('*/Threads.md')
        # Six notes with a fault of their own, earlier in the alphabet than the companion folder.
        for number in range(6):
            self.seed(f'aaa/n{number}.md', '---\ntitle: acik\n')

    def opening(self, **options):
        return json.loads(self.session_start(**options))['hookSpecificOutput']['additionalContext']

    def write(self, text):
        self.threads.write_text(text, encoding='utf-8')
        self.output('sync')

    def test_the_opening_and_doctor_name_the_file_and_the_lines(self):
        for size in (1, 400):  # below and above the size limit of Threads.md
            with self.subTest(size=size):
                self.write(REPEATED + BODY + 'Geçmiş satırı uzun.\n' * size)
                text = self.opening()
                self.assertRegex(text, r'Threads\.md.*line 5 .*line 3')
                self.assertNotIn('REPEATED_BODY_CANARY', text)
                self.assertNotIn('private or untrusted', text)
                self.assertEqual('1 unreadable handoff file is over its limit' in text, size == 400)
                human = self.human('doctor').splitlines()
                at = next(i for i, line in enumerate(human) if line.startswith('Okunamayan'))
                self.assertRegex(human[at + 1], r'Threads\.md: .*3\. .*5\. satır')
        self.write(REPEATED.replace('modified: 2026-12-01\n', '') + BODY)
        text = self.opening()
        self.assertIn('REPEATED_BODY_CANARY', text)
        self.assertNotIn('front matter is broken', text)

    def test_a_file_that_cannot_be_read_is_not_called_broken_front_matter(self):
        self.write(BODY)
        # A sync service holding the file, or a cloud file not downloaded yet: every read fails.
        launcher = patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py')
        locked = ('import builtins, io\n'
                  'real = io.open\n'
                  'def held(file, *args, **kwargs):\n'
                  "    if str(file).endswith('Threads.md'):\n"
                  "        raise PermissionError(13, 'Permission denied', str(file))\n"
                  '    return real(file, *args, **kwargs)\n'
                  'io.open = builtins.open = held\n')
        launcher.write_text(locked + launcher.read_text(encoding='utf-8'), encoding='utf-8')
        text = self.opening(process=True, launcher=launcher)
        self.assertIn('Missing/unavailable companion sources: Threads.md.', text)
        self.assertIn('Threads.md exists, but the file could not be read just now', text)
        self.assertNotIn('read it again', text)  # it may be private: the opening cannot know
        self.assertNotIn('front matter is broken', text)

    def test_other_faults_point_to_doctor_and_a_hidden_file_gets_no_explanation(self):
        for header, broken in (('---\ntitle: x\n', True), ('---\ntitle: [a\n---\n', True),
                             ('---\nvisibility: private\n---\n', False), ('---\nvisibility: gizli\n---\n', False),
                             ('---\nmeta:\n  visibility: private\n---\n', False)):
            with self.subTest(header):
                self.write(header + BODY + 'Geçmiş satırı uzun.\n' * 400)
                text = self.opening()
                self.assertNotIn('REPEATED_BODY_CANARY', text)
                self.assertIn('Missing/unavailable companion sources: Threads.md.', text)
                self.assertEqual('it cannot be read; `beyin.py doctor' in text, broken)
                self.assertEqual('front matter is broken' in text, broken)
                self.assertEqual('1 private or untrusted handoff file is over its limit' in text, not broken)



NOTES = int(os.environ.get('BEYIN_PROPERTY_NOTES', 0))
OPEN = ('public', 'internal')
START, END = lint.MOC_START_MARKER, lint.MOC_END_MARKER


def nfc(text):
    return unicodedata.normalize('NFC', text)


def words(text, letter):
    return set(re.findall(rf'(?<!\w){letter}\d+z', text))


def finished(rng):
    note = gen.note(rng, unfinished=0)
    try:
        return note, sync.parse(note.text)[1].removeprefix('\ufeff')
    except ValueError:  # YAML that sync refuses with a warning: the text below is still a note
        lines = note.text.splitlines(keepends=True)
        end = next(index for index, line in enumerate(lines[1:], 1) if line.strip() == '---')
        return note, ''.join(lines[end + 1:])


def links_agree(rng):
    """Lint, search, doctor and graf see each link a reader can click, and none in code or a comment."""
    note, body = finished(rng)
    unix = body.replace('\r\n', '\n')
    live, dead = words(' '.join(note.links), 'h') & words(body, 'h'), words(' '.join(note.dead), 'h')
    for name, found in (('lint', [link['raw'] for link in lint.extract_wikilinks(body)]),
                        ('search', [raw for raw, _ in core._link_keys({'text': body, 'source': 'a.md'})]),
                        ('doctor', [match[1] for match in references.WIKI.finditer(references._blank_code(unix))]),
                        ('graf', graf.WIKILINK.findall(graf._wikilink_metni(unix)))):
        found = words(' '.join(found), 'h')
        assert not found & dead, (name, 'reads as a link', found & dead)
        assert not live - found, (name, 'misses', live - found)


def words_stay_under_their_heading(rng):
    """Search finds each word under the heading it was written under."""
    note, body = finished(rng)
    want, heads = {}, []
    for level, title, own in note.sections:
        if level:
            heads = [head for head in heads if head[0] < level] + [(level, nfc(title))]
        want.update(dict.fromkeys(words(' '.join(own), 'm') & words(body, 'm'), ' > '.join(head for _, head in heads[-2:])))
    got = collections.defaultdict(set)
    for head, start, end in passage.split_blocks(body):
        for word in words(body[start:end], 'm'):
            got[word].add(nfc(head))
    for word, head in want.items():
        assert got[word] == {head}, (word, 'written under', head, 'found under', got[word])


def an_unclosed_comment_hides_nothing(rng):
    """`%% not: ...` or `<!-- ...` that nobody closed, above diagrams and whole comments that hold the closing mark."""
    opener, mark, whole = rng.choice((('%% not: sonra', '%% düğüm', '%%borç%%'), ('<!-- sonra bak', 'A-->B', '<!-- borç -->')))
    parts, want = [opener], {}
    for number in range(rng.randint(1, 6)):
        pad, first = rng.choice((('', ''), ('  ', '- '), ('> ', '> '), ('   ', '1. ')))
        want[f'm{number}z'] = f'Bölüm {number}'
        parts += [f'## Bölüm {number}', '', f'm{number}z' + rng.choice(('', ' ' + whole)), '',
                  f'{first}```mermaid\n{pad}{mark}\n{pad}```', '']
    text = '\n'.join(parts)
    assert {word: head for head, start, end in passage.split_blocks(text) for word in words(text[start:end], 'm')} == want


def open_topics_are_found(rng):
    """The open topics of Threads.md are the ones under its open headings, with no text of code or comments."""
    note = gen.threads(rng, unfinished=0)
    want, active = [], True
    for level, title, _ in note.sections[1:]:
        if level <= 2:
            active = level == 1 or title in ('Active', 'Aktif', 'Açık konular')
        elif level == 3 and active:
            want.append(nfc(title))
    if want:
        assert [nfc(title) for title, _ in triage._thread_topics(note.text.removeprefix('\ufeff'))] == want


def private_is_private_everywhere(rng):
    """Sync reads the front matter as written, and no other reader opens a note that sync keeps closed."""
    note = gen.note(rng, unfinished=0, private=rng.random() < .4)
    path = Path(FOLDER.name) / 'notes' / 'a.md'
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(note.text.encode())
    try:
        meta, body = sync.parse(note.text)
    except ValueError:
        hidden = True
        assert not note.private or sync._header_says_private(note.text), 'the warning would name a private note'
    else:
        hidden = note.private
        assert (core.effective_visibility(meta) not in OPEN) == note.private, meta
        read = {nfc(key): [nfc(part) for part in value] if isinstance(value, list) else nfc(value) if isinstance(value, str)
                else value for key, value in meta.items()}
        assert all(read[key] == value or value is ... for key, value in note.properties.items()), (read, note.properties)
        assert words(body, 'm') == words(note.text, 'm')
    if not sync._has_conflict_markers(note.text):
        assert companion._front_matter_withheld(path) == hidden
        assert triage._scan_allowed(path, path.parents[1], frozenset()) == (not hidden)


def a_cut_private_note_stays_private(rng):
    """Cloud sync or a crash cut the file: a header that was closed still says private."""
    text = gen.note(rng, private=True, unfinished=0).text
    text = text[:rng.randrange(len(text) + 1)]
    try:
        meta = sync.parse(text)[0]
    except ValueError:
        return
    lines = text.removeprefix('\ufeff').splitlines()
    if lines and lines[0].strip() == '---':
        assert core.effective_visibility(meta) not in OPEN, meta


def a_header_keeps_what_the_person_wrote(rng):
    """task-update and note_update change their own fields and nothing else, and then nothing at all."""
    note = gen.note(rng, unfinished=0)
    try:
        meta, body, warnings, _ = sync._parse_frontmatter(note.text)
    except ValueError:
        return
    if not meta:
        return
    wanted = dict(meta, **rng.choice(({}, {'status': 'waiting'}, {'title': 'Yeni: ad # 1'}, {'revision': 2, 'owner': 'Ayşe'})))
    header = sync.rewrite_header(note.text, body, wanted)
    read, rest, said, _ = sync._parse_frontmatter(header + body)
    assert (read, rest) == (wanted, body) and set(said) <= set(warnings), (read, said)
    assert sync.rewrite_header(header + body, body, wanted) == header
    if wanted == meta:
        assert header + body == note.text


def an_edit_changes_only_its_place(rng):
    """note-edit finds the text a person copied where it stands, and leaves the rest."""
    text = gen.note(rng, unfinished=0).text
    start = rng.randrange(len(text))
    old = text[start:start + rng.choice((3, 20, 200))]
    if old.startswith('\n') or old.endswith('\r'):
        return
    crlf = '\r\n' in text
    found = notes._anchor_matches(text, old.replace('\r\n', '\n'), crlf)
    assert (start, start + len(old)) in found or '\n' in text.replace('\r\n', '') and crlf, (old, found)
    if len(found) == 1:
        after = notes._replace_anchor(text, *found[0], 'yeni\nsatır', crlf)
        assert after.startswith(text[:found[0][0]]) and after.endswith(text[found[0][1]:]), after


def moc_writes_only_its_own_block(rng):
    """Markers shown as an example in code are not the block; a second run writes nothing."""
    writer = gen.Writer(rng, unfinished=0)
    writer.header(False)
    for _ in range(rng.randint(1, 4)):
        rng.choice((writer.paragraph, writer.heading, writer.bullets, writer.fence, writer.item_fence, writer.table, writer.comment))()
        writer.lines += rng.choice(([''], ['', '```', START, 'örnek', END, '```', ''], ['', f'`{START}` ile `{END}` arası', '']))
    before = '\n'.join(writer.lines)
    after = rng.choice(('', f'\nson `{START}`\n', f'\n- a\n  ```\n  {START}\n  {END}\n  ```\n'))
    if rng.random() < .3:
        before, after = before.replace('\n', '\r\n'), after.replace('\n', '\r\n')
    with tempfile.TemporaryDirectory(dir=FOLDER.name) as vault:
        target = Path(vault, 'knowledge', 'MOC.md')
        target.parent.mkdir()
        Path(vault, 'knowledge', 'Açık.md').write_text('# Açık\n', encoding='utf-8')
        Path(vault, 'knowledge', 'Saklı.md').write_text('---\ngizli: evet\n---\n# Saklı\n', encoding='utf-8')
        text = f'{before}{START}\neski\n{END}{after}'
        target.write_bytes(text.encode())
        try:
            sync.parse(text)
        except ValueError:
            return
        lint.generate_moc(vault)
        new = target.read_bytes().decode()
        assert new.startswith(before + START) and new.endswith(END + after), new
        block = new[len(before):len(new) - len(after)]
        assert 'Açık' in block and 'Saklı' not in block and 'eski' not in block, block
        assert lint.generate_moc(vault)['status'] == 'unchanged'


def compact_loses_no_line(rng):
    """Every line of Threads.md and Last-Session.md stays or goes to the archive, once and in order; then it rests."""
    name, make = rng.choice((('Threads.md', gen.threads), ('Last-Session.md', gen.last_session)))
    text, pointer = make(rng).text, compact.POINTER.format('Arşiv/a.md')
    limit = len(text) // rng.choice((2, 3))
    plan = compact.plan(text, name, limit, pointer)
    if plan is None:
        return
    split, ending = compact.LINE.findall, plan['newline']
    lines, moved = split(text.removeprefix('\ufeff')), set(plan['moved_lines'])
    added = {pointer + ending, compact.ADDED_HISTORY[name] + ending, ending}
    for part, want, extra in (('live', [line for at, line in enumerate(lines) if at not in moved], added),
                              ('archive', [line for at, line in enumerate(lines) if at in moved],
                               {line if line.endswith('\n') else line + ending for line in lines if line.startswith('#')})):
        for line in split(plan[part].removeprefix('\ufeff')):
            if want and line in (want[0], want[0] + ending):
                want.pop(0)
            else:
                assert line in extra, (part, 'has a new line', line)
        assert not want, (part, 'lost', want[0])
    assert companion.companion_chars(name, plan['live']) <= limit or compact.plan(plan['live'], name, limit, pointer) is None


CHECKS = {links_agree: 600, words_stay_under_their_heading: 900, an_unclosed_comment_hides_nothing: 300,
          open_topics_are_found: 700, private_is_private_everywhere: 700, a_cut_private_note_stays_private: 1500,
          a_header_keeps_what_the_person_wrote: 900, an_edit_changes_only_its_place: 600,
          moc_writes_only_its_own_block: 60, compact_loses_no_line: 300}


class ParserPropertiesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global FOLDER
        FOLDER = tempfile.TemporaryDirectory()
        cls.addClassCleanup(FOLDER.cleanup)

    def test_generated_notes(self):
        for check, count in CHECKS.items():
            with self.subTest(check=check.__name__):
                for seed in range(NOTES or count):
                    try:
                        check(random.Random(seed))
                    except Exception as error:
                        raise AssertionError(f'seed {seed}: {type(error).__name__}: {str(error)[:600]}') from error





class SettingsBomTest(unittest.TestCase):
    def test_machine_local_settings_accept_one_utf8_bom(self):
        readers = {
            'hygiene.json': (beyin_v3_hygiene.read_settings, {'word_cap_warning': True, 'max_words': 800}),
            'inbox-report.json': (beyin_v3_hygiene.read_inbox_settings, {'enabled': True}),
            'companion-limits.json': (beyin_v3_companion.read_limits, {'Last-Session.md': 9000}),
            'companion-context.json': (beyin_v3_companion.read_context, {'context_chars': 9000}),
            'parallel-sessions.json': (beyin_v3_parallel.read_settings, {'schema': 1, 'enabled': True}),
            'project-context.json': (beyin_v3_bridge.project_context_settings, {'enabled': True}),
            'devices.json': (beyin_v3_devices.read_settings, {'schema': 1, 'level': 'computers'}),
            'hermes-platforms.json': (beyin_v3_hermes.read_platforms, {'attended': ['ornek'], 'unattended': []}),
            'chat-trace.json': (beyin_v3_chat_trace.settings, {'schema': 1, 'enabled': True}),
            'jev.json': (lambda state: beyin_v3_jev_client.inspect_config(state, kill=False)['mode'], {'mode': 'shadow'}),
            'jev-auto-context-audit.json': (beyin_v3_jev.load_audit_config, {'enabled': True}),
            'mutation-queue-settings.json': (beyin_v3_mutation.read_settings, {'schema': 1, 'enabled': True}),
        }
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        state = Path(temporary.name)
        for name, (reader, value) in readers.items():
            with self.subTest(name=name):
                path, raw = state / name, json.dumps(value).encode('utf-8')
                missing = reader(state)
                path.write_bytes(raw)
                plain = reader(state)
                self.assertNotEqual(plain, missing)  # the sample really changes the setting
                path.write_bytes(b'\xef\xbb\xbf' + raw)
                self.assertEqual(reader(state), plain)
                path.write_bytes(b'\xef\xbb\xbf' * 2 + raw)  # a second BOM is still damage
                self.assertNotEqual(reader(state), plain)




_time_ns = time.time_ns
QUERY = 'nebula kalibrasyon planı'

def weak_signature(st):
    """A filesystem whose stat cannot see a rewrite that restores size and mtime."""
    return (st.st_size, st.st_mtime_ns, 0, '0')

class PromptSignatureTest(VaultCase):
    def setUp(self):
        super().setUp()
        for number in range(12):
            self.write(f'other-{number}', f'Bahçe sulama notu {number}: domates ve biber sırası.')
        self.note = self.write('target', 'Nebula kalibrasyon planı: önce mercek, sonra ayna ölçülür.')
        self.second = self.write('second', 'Nebula kalibrasyon planı için yedek ayna listesi hazır.')
        self.engine = sync.SyncEngine(self.vault, self.state)
        self.store = self.engine.store
        self.addCleanup(self.store.close)
        self.minutes = 0
        self.sync()
        self.sync()

    def write(self, id, text, visibility='internal'):
        return self.seed(f'{id}.md', f'---\nid: {id}\nkind: note\nvisibility: {visibility}\n---\n{text}\n')

    def sync(self):
        self.minutes += 1
        offset = self.minutes * 60_000_000_000
        with patch.object(sync.time, 'time_ns', side_effect=lambda: _time_ns() + offset):
            self.engine.sync()

    def rewrite(self, path, old, new):
        st, before = path.stat(), path.read_bytes()
        after = before.replace(old.encode('utf-8'), new.encode('utf-8'))
        self.assertNotEqual(after, before)
        self.assertEqual(len(after), len(before))
        path.write_bytes(after)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(weak_signature(path.stat()), weak_signature(st))

    def ids(self, result):
        return {record['id'] for record in result['records']}

    def search(self):
        return self.store.context_for('claude', QUERY, strict=True)

    def opening(self):
        return self.store.snapshot_context(limit=2)

    def test_read_only_selected_notes_and_recheck_visibility(self):
        calls = {'command': lambda: self.store.retrieve(QUERY, explicit=True, limit=2),
                 'list': lambda: self.store.retrieve(QUERY, explicit=True, limit=2, list_mode=True),
                 'opening': lambda: self.store.context_for('claude', QUERY, limit=2),
                 'open notes': self.opening, 'prompt': self.search}
        original, read = Path.read_bytes, []

        def counted(path):
            if path.suffix == '.md':
                read.append(path.stem)
            return original(path)

        for name, call in calls.items():
            read.clear()
            with self.subTest(name), patch.object(Path, 'read_bytes', counted):
                shown = self.ids(call())
                self.assertEqual(len(shown), 2)
                self.assertEqual(set(read), shown)
                if name == 'open notes':
                    self.assertEqual(len(read), 2)
        self.rewrite(self.note, 'visibility: internal', 'visibility: private ')
        for name, call in calls.items():
            with self.subTest(name):
                shown = self.ids(call())
                self.assertTrue(shown)
                self.assertNotIn('target', shown)
        self.sync()
        self.assertEqual(self.ids(self.search()), {'second'})

    def test_one_odd_row_does_not_cost_the_opening(self):
        shown = self.ids(self.opening())
        for payload in (b'{"id":"odd","source":"gone.md","visibility":"internal"}', '{"source":"gone.md"}'):
            with self.subTest(payload):
                with self.store._connect() as db:
                    db.execute("INSERT OR REPLACE INTO records VALUES ('odd',?)", (payload,))
                self.assertEqual(self.ids(self.opening()), shown)

    def test_an_opening_shows_no_note_that_changed_or_became_private(self):
        shown = sorted(self.ids(self.opening()))
        first, second = (self.vault / f'{id}.md' for id in shown)
        self.rewrite(first, 'visibility: internal', 'visibility: private ')
        second.unlink()
        result = self.opening()
        self.assertEqual(len(result['records']), 2)
        self.assertFalse(self.ids(result) & set(shown))
        self.assertEqual(result['stale_count'], 2)

    def test_same_size_edit_then_deletion(self):
        self.rewrite(self.note, 'mercek', 'filtre')
        for state in ('changed', 'deleted'):
            if state == 'deleted':
                self.note.unlink()
            result = self.search()
            self.assertEqual((self.ids(result), result['stale_count']), ({'second'}, 1))

    def test_every_match_made_private_delivers_nothing(self):
        for path in (self.note, self.second):
            self.rewrite(path, 'visibility: internal', 'visibility: private ')
        result = self.search()
        self.assertEqual(result['records'], [])

    def test_same_clock_tick_cannot_publish_a_private_note(self):
        # The sync cache cannot see this change on a filesystem with a weak signature.
        with patch.object(sync, '_stat_signature', weak_signature):
            self.sync()
            self.sync()
            self.rewrite(self.note, 'visibility: internal', 'visibility: private ')
            self.sync()
            self.assertEqual(self.ids(self.search()), {'second'})

    def test_note_deleted_during_the_search_is_not_delivered(self):
        original, calls = self.store._eligible, []

        def eligible(*args, **kwargs):
            result = original(*args, **kwargs)
            if not calls:
                self.note.unlink()
            calls.append(1)
            return result
        with patch.object(self.store, '_eligible', eligible):
            result = self.store.context_for('claude', QUERY, strict=True)
        self.assertEqual(self.ids(result), {'second'})

    def test_a_note_made_private_while_the_notes_are_ranked_is_not_delivered(self):
        original = search.rank

        def rank(*args, **kwargs):
            found = original(*args, **kwargs)
            self.note.unlink()
            self.rewrite(self.second, 'visibility: internal', 'visibility: private ')
            return found
        with patch.object(search, 'rank', rank):
            result = self.store.context_for('claude', QUERY, strict=True)
        self.assertEqual(result['records'], [])
        self.assertTrue(result['abstained'])

    def test_file_links_follow_the_current_exclusion_rules(self):
        for folder, expected in [('private', {'second'}), ('node_modules', {'second'}), ('Ortak Depo', {'target', 'second'})]:
            moved = self.vault / folder / 'target.md'
            moved.parent.mkdir()
            os.replace(self.note, moved)
            self.link(self.note, moved)
            result = self.search()
            self.assertEqual((self.ids(result), result['stale_count']), (expected, 2 - len(expected)), folder)
            if folder == 'Ortak Depo':
                for name, key in (('index.json', 'excluded_dirs'), ('index-root.json', 'root_excluded_dirs')):
                    config = self.store.state_dir / name
                    config.write_text(json.dumps({key: ['ortak depo']}), encoding='utf-8')
                    self.assertEqual(self.ids(self.search()), {'second'})
                    config.unlink()
            self.note.unlink()
            os.replace(moved, self.note)

    def test_a_linked_folder_is_followed_to_where_it_ends(self):
        for folder, delivered in (('private', {'second'}), ('arsiv', {'second', 'deep'})):
            with self.subTest(folder):
                note = self.write('konu/alt/deep', 'Nebula kalibrasyon planı derin ayna notu.')
                note.write_bytes(note.read_bytes().replace(b'konu/alt/deep', b'deep'))
                self.sync()
                self.sync()
                moved = self.vault / folder
                os.replace(self.vault / 'konu', moved)
                self.link(self.vault / 'konu', moved)
                self.assertEqual(self.ids(self.search()) - {'target'}, delivered)
                (self.vault / 'konu').unlink()
                os.replace(moved, self.vault / 'konu')

    def test_a_companion_snapshot_follows_the_same_link_rule(self):
        probe = self.vault.parent / 'link-probe'
        try:
            probe.symlink_to(self.vault, target_is_directory=True)
        except OSError as exc:  # Skip the whole test: a skip inside subTest continues with moved files.
            self.skipTest(f'symlinks unavailable: {exc.errno}')
        probe.unlink()
        for folder, delivered in (('private', []), ('arsiv', ['Last-Session.md'])):
            with self.subTest(folder):
                note = self.vault / 'Echo' / 'Last-Session.md'
                note.parent.mkdir()
                note.write_bytes('# Oturum\n\nNebula devir notu.\n'.encode('utf-8'))
                self.sync()
                self.assertEqual(len(self.store.source_snapshot(['Last-Session.md'])['records']), 1)
                moved = self.vault / folder
                os.replace(note.parent, moved)
                self.link(note.parent, moved)
                result = self.store.source_snapshot(['Last-Session.md'])
                self.assertEqual([Path(record['source']).name for record in result['records']], delivered)
                self.assertEqual(result['stale_excluded'], 0 if delivered else 1)
                note.parent.unlink()
                (moved / 'Last-Session.md').unlink()
                moved.rmdir()

    def link(self, path, target):
        try:
            path.symlink_to(target, target_is_directory=target.is_dir())
        except OSError as exc:
            os.replace(target, path)
            self.skipTest(f'symlinks unavailable: {exc.errno}')

    def test_a_locked_index_is_not_waited_for_long(self):
        self.store = runtime.MemoryStore(self.store.state_dir, self.vault, read_only=True, busy_timeout=0.05)
        lock = sqlite3.connect(self.store.database, isolation_level=None)
        self.addCleanup(lock.close)
        lock.execute('BEGIN EXCLUSIVE')
        started = time.monotonic()
        self.assertRaises(sqlite3.OperationalError, self.store.context_for, 'claude', QUERY, strict=True)
        self.assertLess(time.monotonic() - started, 2)

    def test_next_match_replaces_a_note_made_private(self):
        def first():
            return self.ids(self.store.context_for('claude', QUERY, strict=True, limit=1))
        (top,) = first()
        paths = {'target': self.note, 'second': self.second}
        self.rewrite(paths[top], 'visibility: internal', 'visibility: private ')
        self.assertEqual(first(), paths.keys() - {top})

    def test_a_read_only_store_verifies_too(self):
        self.store = runtime.MemoryStore(self.store.state_dir, self.vault, read_only=True)
        self.addCleanup(self.store.close)
        self.rewrite(self.note, 'visibility: internal', 'visibility: private ')
        self.assertEqual(self.ids(self.search()), {'second'})

    def test_undelivered_rewrite_never_reaches_the_prompt(self):
        for number in range(6):
            self.rewrite(self.vault / f'other-{number}.md', 'visibility: internal', 'visibility: private ')
        result = self.store.context_for('claude', 'bahçe sulama domates biber', strict=True)
        self.assertTrue(result['records'])
        self.assertFalse(self.ids(result) & {f'other-{number}' for number in range(6)})

    def opened(self, prompt):
        """(ids that a prompt brings, notes whose files it opened)."""
        original, read = Path.read_bytes, []

        def counted(path):
            if path.suffix == '.md':
                read.append(path.stem)
            return original(path)
        with patch.object(Path, 'read_bytes', counted):
            return self.ids(self.store.context_for('claude', prompt, strict=True)), set(read)

    def test_a_prompt_opens_only_the_notes_it_may_bring(self):
        # On a busy disk or behind a virus scanner every opened file costs a prompt some of its few seconds (#1534).
        words = 'çorba masa duvar yangın ölçü müzik kamp hedef renk gübre poster fener liman köprü saksı'.split()
        for number in range(60):
            self.write(f'kalabalik-{number}', ' '.join(words[(number + step) % len(words)] for step in (0, 3, 7)) + ' listesi.')
        self.sync()
        long = ' '.join(words) + ' sonra yine baktım ama kimse bir şey söylemedi, sen ne dersin bu işe'
        shown, read = self.opened(long)
        self.assertEqual(shown, set())
        self.assertLessEqual(len(read), 1)
        shown, read = self.opened(QUERY)
        self.assertEqual(shown, {'target', 'second'})
        self.assertLessEqual(len(read - shown), 1)
        for number in range(9):
            self.write(f'nebula-{number}', f'Nebula kalibrasyon planı {number}: ' + 'ayna ölçümü tamam. ' * number)
        self.sync()
        shown, read = self.opened(QUERY)
        self.assertEqual((len(shown), read), (3, shown))

    def test_a_note_that_changed_gives_its_place_to_the_next_one(self):
        folder = self.vault / 'konu'
        for number in range(6):
            self.write(f'konu/sira-{number}', f'Nebula kalibrasyon planı {number}: ayna, mercek ve filtre sırası.')
        self.sync()
        self.sync()
        first = self.ids(self.search())
        self.assertEqual(len(first), 3)
        changes = {'edited': lambda path: self.rewrite(path, 'kalibrasyon', 'kalibrasyom'), 'deleted': lambda path: path.unlink(),
                   'private': lambda path: self.rewrite(path, 'visibility: internal', 'visibility: private ')}
        gone = set()
        for name, change in changes.items():
            top = sorted(self.ids(self.search()))[0]
            with self.subTest(name):
                change(next(path for path in self.vault.rglob('*.md') if f'\nid: {top}\n' in path.read_text(encoding='utf-8')))
                gone.add(top)
                shown = self.ids(self.search())
                self.assertEqual(len(shown), 3)
                self.assertFalse(shown & gone)
        os.replace(folder, self.vault / 'tasindi')
        self.assertEqual(self.ids(self.search()), {'target', 'second'} - gone)

    def test_reading_a_note_late_changes_no_answer(self):
        """Notes of one small vocabulary, a third of them changed since the sync: the answer is the one that reading
        every match at once gives."""
        chance = random.Random(5)  # meets the later note, the diary and the notes of a project asked for by name too
        words = sorted({''.join(chance.choice(('ba', 'ko', 'zi', 'tur', 'men', 'şe', 'lağ', 'dö')) for _ in range(3)) for _ in range(40)})
        projects = [word.title() for word in words[:3]]
        for number in range(90):
            some, folder = chance.sample(words, 5), chance.choice(('isler', 'ev', 'daily', 'arsiv'))
            name = f'2026-0{1 + number % 9}-{10 + number // 9}' if folder == 'daily' else f'{some[0].title()} {some[1]} {number}'
            self.seed(f'{folder}/{name}.md', f'---\nid: n{number}\nvisibility: internal\nproject: {chance.choice(projects)}\n'
                      f'updated_at: 2026-0{1 + number % 9}-01\n---\n# {name}\n\n{" ".join(some)} {some[0]}.example.com '
                      f'2026/{400 + number}\n\n{" ".join(chance.sample(words, 6))}.\n')
        self.sync()
        self.sync()
        paths = sorted(path for folder in ('isler', 'ev', 'daily', 'arsiv') for path in (self.vault / folder).glob('*.md'))
        for number, path in enumerate(chance.sample(paths, 30)):
            if number % 3 == 0:
                path.unlink()
            else:
                self.rewrite(path, 'visibility: internal', 'visibility: private ' if number % 3 == 1 else 'visibility: internai')
        if chance.random() < .5:
            os.replace(self.vault / 'arsiv', self.vault / 'tasindi')
        forms = ('{0} {1} ne zaman konuşmuştuk', '{0} hakkında ne biliyoruz', "{0}'yi aç", '{0}.example.com ne durumda', '2026/{2} neydi',
                 '{0} {1} nerede kaldı', '{0} kimdi', '{0} notunu aç', '{0} için ne karar vermiştik', '{3} {0}')
        prompts = [form.format(*(word.title() if chance.random() < .5 else word for word in chance.sample(words, 2)),
                               400 + chance.randrange(90), chance.choice(projects)) for form in forms for _ in range(8)]
        prompts += [' '.join(chance.choices(words, k=30)) for _ in range(4)]
        brought = 0
        for prompt in prompts:
            for project in (None, projects[0]):
                with self.subTest(prompt, project=project):
                    late = self.store.context_for('claude', prompt, strict=True, project=project)
                    with patch.object(self.store, '_homepage_dependent', lambda records: True):  # every match is read at once
                        early = self.store.context_for('claude', prompt, strict=True, project=project)
                    brought += bool(late['records'])
                    late.pop('stale_count'), early.pop('stale_count')  # of the notes that were looked at
                    self.assertEqual(late, early)
        self.assertGreater(brought, 10)

    def crowd(self):
        paths = [self.write(f'crowd-{number}', 'zorblax başka konu listesi mercek filtre.') for number in range(6)]
        self.write('rare', '# x\nzorblax kurulum adımı mercek.')
        self.sync()
        self.sync()
        for path in paths:
            self.rewrite(path, 'visibility: internal', 'visibility: private ')

    def rare(self):
        return self.store.context_for('claude', 'zorblax', strict=True)

    def test_a_filesystem_without_a_change_time_is_searched_as_before(self):
        def stats(st, **fields):
            return SimpleNamespace(st_mode=st.st_mode, st_size=st.st_size, st_ino=0, st_reparse_tag=0, **fields)

        def fat(path, follow_symlinks=True):
            st = os.stat(path, follow_symlinks=follow_symlinks)
            tick = st.st_mtime_ns - st.st_mtime_ns % 2_000_000_000
            return stats(st, st_mtime_ns=tick, st_ctime_ns=tick)

        def windows(path, follow_symlinks=True):
            st = os.stat(path, follow_symlinks=follow_symlinks)
            return stats(st, st_mtime_ns=st.st_mtime_ns, st_ctime_ns=1_700_000_000_000_000_001, change_time=False)
        for source_stat in (fat, windows):
            with self.subTest(source_stat.__name__), patch.object(runtime, 'source_stat', source_stat), \
                    patch.object(sync, 'source_stat', source_stat):
                self.crowd()
                result = self.rare()
                self.assertEqual(self.ids(result), {'rare'})
                self.assertEqual(result['stale_count'], 6)

    @unittest.skipUnless(temp_has_change_time(), 'the temporary folder is on a filesystem without a change time')
    def test_undelivered_rewrite_no_longer_affects_ranking(self):
        self.crowd()
        result = self.rare()
        self.assertEqual(self.ids(result), {'rare'})
        self.assertEqual(result['stale_count'], 6)
        self.sync()
        with self.store._connect() as db:
            payload, = db.execute("SELECT payload FROM records WHERE id='crowd-0'").fetchone()
        self.assertEqual(json.loads(payload)['visibility'], 'private')

    @unittest.skipUnless(os.name == 'nt', 'Windows reads the change time itself')
    def test_without_a_change_time_the_creation_time_is_used(self):
        for reader in (lambda: lambda path, follow_symlinks: 0, Mock(side_effect=OSError)):
            with patch.object(runtime, '_windows_change_time', reader):
                self.assertEqual(runtime._stat_signature(runtime.source_stat(self.note)),
                                 runtime._stat_signature(os.stat(self.note)))

    @unittest.skipUnless(os.name == 'nt', 'Windows reads the change time itself')
    def test_an_unreadable_change_time_is_never_settled(self):
        read = runtime._windows_change_time()
        before = time.time_ns()
        self.assertGreaterEqual(read(self.vault / 'missing.md'), before)

    def test_a_link_is_not_followed_when_the_scan_asks_not_to(self):
        link = self.vault / 'link.md'
        try:
            link.symlink_to(self.note)
        except OSError as exc:
            self.skipTest(f'symlinks unavailable: {exc.errno}')
        before = runtime.source_stat(link, follow_symlinks=False).st_ctime_ns
        self.note.write_bytes(self.note.read_bytes() + b'more')
        self.assertEqual(runtime.source_stat(link, follow_symlinks=False).st_ctime_ns, before)

    @unittest.skipUnless(os.name == 'nt', 'Windows handles')
    def test_reading_many_notes_leaves_no_handle_open(self):
        kernel = ctypes.WinDLL('kernel32')
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]

        def handles():
            count = wintypes.DWORD()
            self.assertTrue(kernel.GetProcessHandleCount(kernel.GetCurrentProcess(), ctypes.byref(count)))
            return count.value
        runtime.source_stat(__file__)
        before = handles()
        for _ in range(500):
            runtime.source_stat(__file__)
        self.assertLess(handles() - before, 100)

class WindowsChangeTimeTest(unittest.TestCase):
    def test_read_change_time_and_release_only_valid_handles(self):
        kernel = Mock()
        with patch.object(ctypes, 'WinDLL', return_value=kernel, create=True):
            read = runtime._windows_change_time.__wrapped__()

        for handle in (None, wintypes.HANDLE(-1).value):
            kernel.CreateFileW.return_value = handle
            with patch.object(time, 'time_ns', return_value=42):
                self.assertEqual(read('note.md'), 42)
            kernel.CloseHandle.assert_not_called()

        kernel.CreateFileW.return_value = 7
        tick = 116_444_736_000_000_001  # 100 ns after the Unix epoch
        for ok, change, expected in ((True, tick, 100), (False, tick, 0), (True, 0, 0)):
            def information(handle, kind, info, size):
                info[3] = change
                return ok

            kernel.GetFileInformationByHandleEx.side_effect = information
            follow = bool(change)
            self.assertEqual(read('note.md', follow_symlinks=follow), expected)
            _, access, share, _, creation, flags, _ = kernel.CreateFileW.call_args.args
            self.assertEqual((access, share, creation, flags), (0x80, 7, 3, 0x02000000 if follow else 0x02200000))
            kernel.CloseHandle.assert_called_once_with(7)
            kernel.CloseHandle.reset_mock()



cli_main = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/beyin_v3.py'))['main']
REQ_FOLDER = Path('.beyin-note-write')
TASK = {'source': 'tasks/fatura.md', 'text': 'Fatura.',
        'metadata': {'id': 'fatura', 'title': 'Fatura', 'status': 'active', 'owner': 'Deniz'}}
RECEIPT = {'event_id': 'is-1', 'summary': 'Plan yazıldı.', 'refs': ['notes/plan.md']}


class RequestFileTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'Örnek Kasa', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, isolated_env(root / 'home'), clear=True))
        self.enterContext(patch.multiple(sys, path=sys.path.copy(), dont_write_bytecode=True))
        self.enterContext(chdir(self.vault))
        Path('notes/plan.md').write_text('# Plan\n\nPazartesi\n', encoding='utf-8')
        REQ_FOLDER.mkdir()

    def cli(self, *args, expect=0):
        result, code = cli_main(['--vault', str(self.vault), '--state', str(self.state), *map(str, args)], return_result=True)
        self.assertEqual(code, expect, result)
        return result

    def request(self, data, path=REQ_FOLDER / 'istek.json'):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def edit(self, old, new, **more):
        return dict(source='notes/plan.md', expected_sha256=self.cli('note-read', 'notes/plan.md')['sha256'],
                    edits=[{'old': old, 'new': new}], **more)

    def test_each_command_that_writes_its_request_takes_the_file_away(self):
        self.cli('mutation-queue', '--enable')
        calls = [
            ('note-create', {'source': 'notes/yeni.md', 'text': 'Yeni', 'metadata': {'id': 'yeni', 'facts': {'gun': 'Salı'}}}),
            ('note-edit', self.edit('Pazartesi', 'Salı')),
            ('task-create', TASK),
            ('task-update', {'id': 'fatura', 'expected_revision': 1, 'changes': {'status': 'done'}}),
            ('homepage-create', {'source': 'notes/Sayfa.md', 'expected_sha256': None, 'title': 'Sayfa', 'project': None,
                                 'selections': [{'source': 'notes/yeni.md', 'fields': [
                                     {'field': 'facts.gun', 'label': 'Gün', 'editable': False}]}]}),
            ('receipt', RECEIPT),
            ('checkpoint', {'receipt': dict(RECEIPT, event_id='is-2')}),
            ('mutation-queue', {'action': 'note_create', 'source': 'notes/sonra.md', 'payload': {'text': 'Sonra'}}),
        ]
        for command, data in calls:
            with self.subTest(command=command):
                path = self.request(data)
                result = self.cli(command, '--file', path, *['--enqueue'] * (command == 'mutation-queue'))
                self.assertFalse(path.exists())
                self.assertIn('removed by Beyin', result['request_file'])
        self.assertIn('Salı', Path('notes/plan.md').read_text(encoding='utf-8'))
        self.assertTrue((REQ_FOLDER / 'writer.lock').exists())

    def test_a_request_that_is_not_written_yet_stays_to_be_corrected(self):
        self.cli('sync')
        stale = dict(self.edit('Pazartesi', 'Salı'), expected_sha256='0' * 64)
        calls = [
            (('note-edit',), stale, 2),
            (('note-edit',), self.edit('Cuma', 'Salı'), 2),
            (('task-update',), {'id': 'yok', 'expected_revision': 1, 'changes': {'status': 'done'}}, 1),
            (('receipt', '--harness', 'claude'), dict(RECEIPT, refs=['notes/yok.md']), 1),
            (('checkpoint', '--dry-run'), {'receipt': RECEIPT}, 0),
            (('checkpoint',), {'receipt': dict(RECEIPT, refs=['notes/yok.md']), 'learn': [{'candidate': 'Ders'}]}, 0),
            (('context',), {'query': 'plan'}, 0),  # only reads: the question is kept nowhere else
        ]
        for command, data, code in calls:
            with self.subTest(command=command, code=code):
                path = self.request(data)
                before = path.read_bytes()
                self.assertNotIn('request_file', self.cli(*command, '--file', path, expect=code))
                self.assertEqual(path.read_bytes(), before)
        path.write_text('{', encoding='utf-8')
        self.cli('note-edit', '--file', path, expect=1)
        self.assertTrue(path.exists())

    def test_text_under_an_unknown_field_is_refused_before_anything_is_written(self):
        self.cli('mutation-queue', '--enable')
        self.cli('task-create', '--file', self.request(TASK))
        note, queued = {'source': 'notes/yeni.md', 'text': 'Yeni'}, {'action': 'note_create', 'source': 'notes/sonra.md'}
        edit = self.edit('Pazartesi', 'Salı')
        calls = [
            ('note-create', note, {'title': 'B'}, {'metadata': {'title': 'B'}}),
            ('note-edit', edit, {'append': 'B'}, {}),
            ('note-edit', edit, {'edits': [dict(edit['edits'][0], after='B')]}, {}),
            ('task-create', dict(TASK, source='tasks/iki.md', metadata=dict(TASK['metadata'], id='iki')), {'next_action': 'B'}, {}),
            ('task-update', {'id': 'fatura', 'expected_revision': 1, 'changes': {'status': 'done'}}, {'text': 'B'}, {}),
            ('receipt', RECEIPT, {'learned': 'B'}, {}),
            ('mutation-queue', dict(queued, payload={'text': 'Sonra'}), {'metadata': {'title': 'B'}}, {}),
            ('mutation-queue', queued, {'payload': {'text': 'Sonra', 'title': 'B'}}, {'payload': {'text': 'Sonra'}}),
        ]
        for command, data, extra, corrected in calls:
            with self.subTest(command=command, extra=extra):
                more = ['--enqueue'] * (command == 'mutation-queue')
                before = {path: path.read_bytes() for path in self.vault.glob('[nrt]*/*.md')}
                path = self.request(dict(data, **extra))
                error = self.cli(command, '--file', path, *more, expect=1)
                self.assertRegex(error['message'], 'has unknown field: (title|append|after|next_action|text|learned|metadata) .*nothing was')
                self.assertEqual({path: path.read_bytes() for path in self.vault.glob('[nrt]*/*.md')}, before)
                self.assertTrue(path.exists())
                # The corrected request meets no trace of the refused one; an empty extra field loses nothing.
                if command != 'note-edit' or 'edits' in extra:
                    self.cli(command, '--file', self.request(dict(data, **corrected, yok=None, bos='')), *more)
                    self.assertFalse(path.exists())

    def test_the_refusal_does_not_repeat_a_name_that_may_be_a_value(self):
        secret = 'sk-ant-api03-' + 'Q7' * 12
        path = self.request({'source': 'notes/yeni.md', 'text': 'Yeni', secret: 'x', 'Kasa şifresi 4821': 'x', 'baslik': 'x'})
        message = self.cli('note-create', '--file', path, expect=1)['message']
        self.assertIn('unknown field: ?, ?, baslik (known: source,', message)

    def test_a_file_kept_anywhere_else_is_never_touched(self):
        paths = [Path('istek.json'), self.vault.parent / 'istek.json', REQ_FOLDER / 'backups/istek.json',
                 REQ_FOLDER / 'istek.txt', Path('notes') / REQ_FOLDER / 'istek.json']
        for number, path in enumerate(paths):
            with self.subTest(path=str(path)):
                self.request({'source': f'notes/n{number}.md', 'text': 'Not'}, path)
                self.assertNotIn('request_file', self.cli('note-create', '--file', path))
                self.assertTrue(path.exists())

    def test_a_link_is_never_followed_or_removed(self):
        target = self.request({'source': 'notes/bag.md', 'text': 'Not'}, self.vault.parent / 'disarida/istek.json')
        try:
            (REQ_FOLDER / 'bag.json').symlink_to(target)
        except OSError:
            self.skipTest('this account may not create links')
        self.cli('note-create', '--file', REQ_FOLDER / 'bag.json')
        self.assertTrue((REQ_FOLDER / 'bag.json').is_symlink() and target.exists())
        # The folder itself leads out of the vault.
        REQ_FOLDER.rename('eski')
        REQ_FOLDER.symlink_to(target.parent, target_is_directory=True)
        self.request(dict(RECEIPT), target)
        self.cli('receipt', '--file', REQ_FOLDER / 'istek.json')
        self.assertTrue(target.exists())

    def test_a_file_that_cannot_be_removed_does_not_fail_the_write(self):
        path = self.request({'source': 'notes/yeni.md', 'text': 'Yeni'})
        with patch.object(Path, 'unlink', side_effect=PermissionError(13, 'held')):
            self.assertNotIn('request_file', self.cli('note-create', '--file', path))
        self.assertTrue(path.exists() and Path('notes/yeni.md').exists())

    def test_the_next_request_saved_under_the_same_name_meanwhile_stays(self):
        path = self.request({'source': 'notes/bir.md', 'text': 'Bir'})
        self.cli('sync')
        from beyin_v3_sync import SyncEngine
        create = SyncEngine.note_create

        def slow(engine, *args, **kwargs):
            self.request({'source': 'notes/iki.md', 'text': 'İkinci istek'}, path)
            return create(engine, *args, **kwargs)
        with patch.object(SyncEngine, 'note_create', slow):
            self.assertNotIn('request_file', self.cli('note-create', '--file', path))
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['source'], 'notes/iki.md')

    def test_a_request_of_the_same_length_saved_within_one_clock_tick_stays(self):
        path = self.request({'source': 'notes/bir.md', 'text': 'Bir'})
        self.cli('sync')
        from beyin_v3_sync import SyncEngine
        create, clock = SyncEngine.note_create, path.stat()

        def slow(engine, *args, **kwargs):
            self.request({'source': 'notes/iki.md', 'text': 'Iki'}, path)
            os.utime(path, ns=(clock.st_atime_ns, clock.st_mtime_ns))  # as HFS+ and exFAT round it
            return create(engine, *args, **kwargs)
        with patch.object(SyncEngine, 'note_create', slow):
            self.assertNotIn('request_file', self.cli('note-create', '--file', path))
        self.assertEqual((path.stat().st_ino, path.stat().st_size), (clock.st_ino, clock.st_size))
        self.assertIn('Iki', path.read_text(encoding='utf-8'))

    def test_the_same_request_sent_again_is_answered_without_a_second_write(self):
        edit = self.edit('Pazartesi', 'Salı', idempotency_key='bir-kez')
        for command, data in (('note-edit', edit), ('receipt', RECEIPT)):
            with self.subTest(command=command):
                self.cli(command, '--file', self.request(data))
                # Sent again although the file is gone: nothing is written, and the answer says where to look.
                error = self.cli(command, '--file', REQ_FOLDER / 'istek.json', expect=1)
                self.assertIn('istek dosyasını kendisi kaldırır', error['hint'])
                before = {path: path.read_bytes() for path in self.vault.glob('[nr]*/*.md')}
                self.assertIn('request_file', self.cli(command, '--file', self.request(data)))
                self.assertEqual({path: path.read_bytes() for path in self.vault.glob('[nr]*/*.md')}, before)



if __name__ == '__main__':
    unittest.main()
