"""What must hold for every note a person could write: seeded notes from note_generator, code fences, hostile lines.

A failure of a generated note names its seed. To look at one:
`CHECK(random.Random(SEED))` with the name of the check. After a change to
a parser, run more notes: BEYIN_PROPERTY_NOTES=20000 python -m unittest tests.v3_parser_properties_test
"""
import collections
import json
import os
import random
import re
import sys
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'template/.claude/scripts'), str(ROOT / 'tests')]
import note_generator as gen
import beyin_v3 as core
import beyin_v3_audit as audit
import beyin_v3_compact as compact
import beyin_v3_companion as companion
import beyin_v3_lint as lint
import beyin_v3_notes as notes
import beyin_v3_passage as passage
import beyin_v3_references as references
import beyin_v3_secrets as secrets
import beyin_v3_sync as sync
import beyin_v3_triage as triage
import graf_kontrol as graf
from beyin_v3_checkpoint import run_checkpoint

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


class GeneratedLawsTest(unittest.TestCase):
    def examples(self, count):
        for self.seed in range(count):
            pick = random.Random(self.seed).choice
            yield pick, lambda: ''.join(pick('aöşıİüğZ19') for _ in range(6))

    def _formatMessage(self, msg, standardMsg):
        return super()._formatMessage(msg, standardMsg) + f' (seed {self.seed})'

    def setUp(self):
        self.seed = None

    def test_search_folds_a_word_the_same_however_it_is_written(self):
        for pick, word in self.examples(3000):
            root, plural, at = pick((('kitap', 'lar', 'da'), ('örnek', 'ler', 'de'), ('şehir', 'ler', 'de'), ('çocuk', 'lar', 'da')))
            text = word() + pick(('', '𝐀', '㎒', 'ℂ', '𝐏𝐋𝐀𝐍')) + root
            folded = core._fold(text)
            self.assertEqual(folded, core._fold(folded))
            self.assertEqual(folded, core._fold(unicodedata.normalize('NFD', text)))
            self.assertEqual(core._stem(core._fold(root + plural + pick(('', at)))), core._fold(root))

    def test_bold_letters_of_a_copied_post_are_found(self):
        self.assertEqual(core._tokens('🚀 𝐘𝐄𝐍İ 𝐊𝐀𝐌𝐏𝐀𝐍𝐘𝐀'), core._tokens('yeni kampanya'))
        self.assertIn('plan', passage._passage_tokens(passage._PROBE))  # so an older passage index is rebuilt

    def test_an_edit_changes_its_own_place_only(self):
        for pick, word in self.examples(3000):
            line = pick(('\n', '\r\n'))
            left, right = pick(('', '\ufeff')) + word() + line, word()
            old, new = '@' + word() + line + '!', word() + '\n' + word()
            text = left + old + right
            spans = notes._anchor_matches(text, old.replace('\r\n', '\n'), line == '\r\n')
            self.assertEqual(spans, [(len(left), len(left + old))])
            self.assertEqual(notes._replace_anchor(text, *spans[0], new, line == '\r\n'),
                             left + new.replace('\n', line) + right)

    def test_passages_leave_no_word_out(self):
        for pick, word in self.examples(1500):
            intro = '# ' + word() + pick(('\n', '\r\n'))
            text = intro + (word() + pick(('', ' ', '. ', '\n'))) * pick((1, 4, 20, 80))
            size, seen = pick((16, 31, 64)), set()
            for _, start, end in passage.split_blocks(text, size, 5):
                self.assertTrue(len(intro) <= start < end <= len(text) and end - start <= size + 5)
                seen.update(range(start, end))
            self.assertFalse([i for i in range(len(intro), len(text)) if i not in seen and not text[i].isspace()])

    def test_a_secret_is_masked_once_and_completely(self):
        with tempfile.TemporaryDirectory() as state:
            for pick, word in self.examples(400):
                value = 'Z9' + word() + 'Fx37'
                text = pick(('password', 'token', 'şifre', 'api_key')) + pick(('=', ': ', ' = ')) + value + pick(('', '.', '\nnot: a'))
                masked, count = secrets.redact(text, state)
                self.assertTrue(count and value not in masked)
                self.assertEqual(secrets.redact(masked, state), (masked, 0))

    def test_a_private_note_stays_private_after_its_title_changes(self):
        spell = {'i': ('i', 'I', 'İ', 'ı', 'I\u0307')}
        for pick, word in self.examples(2000):
            key, value = (''.join(pick(spell.get(c, (c, c.upper()))) for c in part) for part in pick((
                ('visibility', 'private'), ('private', 'yes'), ('gizli', 'evet'), ('özel', '1'), ('tags', '#gizli/ev'), ('etiket', 'özel'))))
            text = pick(('\n', '\r\n')).join(('---', f'{key}: "{value}"', '---', word()))
            metadata, body = sync.parse(text)
            self.assertEqual(core.effective_visibility(metadata), 'private')
            self.assertTrue(sync.header_hides(sync.rewrite_header(text, body, dict(metadata, title='a')) + body))


class FenceTest(unittest.TestCase):
    """CommonMark: the info string of a backtick fence holds no backtick, and a closing fence nothing but spaces.

    A reader that takes ```kod``` for an opener skips the rest of the note."""
    INLINE = ('```kod```', '```kod``` ile dene', '   ````a```b````', '```a`b')
    # (opener, a line that is not its closer, closer)
    FENCES = (('```python', '```not-a-close', '```'), ('```', '```kod```', '``` \t'),
              ('~~~ a`b', '~~~ not-a-close', '~~~~'))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-fence-')
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def test_every_reader_goes_on_after_an_inline_code_line(self):
        for line in self.INLINE:
            for newline in ('\n', '\r\n'):
                with self.subTest(line=line, newline=newline):
                    text = newline.join(('# Not', line, '## Sonra', '[[yok-not]]', '[x](yok.md)', ''))
                    self.assertEqual([row['file_target'] for row in lint.extract_wikilinks(text)], ['yok-not'])
                    self.assertEqual([row['file_target'] for row in lint.extract_markdown_links(text)], ['yok.md'])
                    self.assertEqual(lint._headings(text), {'not', 'sonra'})
            with self.subTest(line=line):
                (self.folder / 'AGENTS.md').write_text(f'# Talimat\n{line}\n[[Silinmiş Not]]\n', encoding='utf-8')
                self.assertEqual([(row['line'], row['target']) for row in references.check(self.folder)['dead']],
                                 [(3, 'Silinmiş Not')])
                text = f'# Not\n\n{line}\n\n## Teslimat\n\nCuma günü.\n'
                self.assertEqual([(head, text[start:end]) for head, start, end in passage.split_blocks(text)],
                                 [('Not', line.strip()), ('Not > Teslimat', 'Cuma günü.')])
                text = f'## Bir\n{line}\n## İki\n- kural\n'
                self.assertEqual(companion.headings(text, 2), [0, text.index('## İki')])
                self.assertEqual(companion.rule_starts(text), [text.index('- kural')])
                self.assertEqual(companion.thread_prose(text), text)
                self.assertEqual(list(notes._rule_lines(text)), ['- kural'])

    def test_a_real_fence_hides_its_example_until_a_bare_closer(self):
        for opener, not_closer, closer in self.FENCES:
            with self.subTest(opener=opener, not_closer=not_closer):
                example = f'{opener}\n{not_closer}\n## Örnek\n- örnek kural\n[[ornek-not]]\n{closer}\n'
                text = f'## Bir\n{example}## İki\n- kural\n[[yok-not]]\n'
                live = text.index('## İki')
                self.assertEqual([row['file_target'] for row in lint.extract_wikilinks(text)], ['yok-not'])
                self.assertEqual(references._blank_code(text), '## Bir\n' + '\n' * example.count('\n') + text[live:])
                self.assertEqual([head for head, _, _ in passage.split_blocks(text)], ['Bir', 'İki'])
                self.assertEqual(companion.headings(text, 2), [0, live])
                self.assertEqual(companion.rule_starts(text), [text.index('- kural\n[[yok')])
                self.assertEqual(list(notes._rule_lines(text)), ['- kural'])

    def test_a_block_on_the_line_of_a_list_item_hides_no_rule_and_no_open_topic(self):
        for block in ('- ```sh\n  npm test\n  ```\n', '1. ~~~\n   npm test\n   ~~~\n', '- ```sh\nnpm test\n```\n'):
            with self.subTest(block=block):
                text = f'# Kurallar\n{block}- kural\n'
                self.assertEqual(companion.rule_starts(text), [text.index(block), text.index('- kural')])
                self.assertEqual(list(notes._rule_lines(text))[1:], ['- kural'])
                lines = f'### Kurulum\n{block}### Fatura\n- KDV\n'.splitlines()
                self.assertEqual(list(triage._unfenced_thread_lines(lines)), ['### Kurulum', '### Fatura', '- KDV'])

    def test_passages_cached_by_an_older_release_are_split_again(self):
        # The cache key is the note, not the splitter: an unchanged note keeps its old passages.
        text = '# Not\n\n```kod```\n\n## Teslimat\n\nCuma günü.\n'
        record = {'id': 'not', 'source': 'knowledge/not.md', 'title': 'Not', 'text': text}
        older = json.loads(passage._FORMAT)
        older[2] = 2  # 3.30.0: the inline line opened a fence that hid the second heading
        with patch.object(passage, '_FORMAT', json.dumps(older, separators=(',', ':'))), \
                patch.object(passage, '_passages', return_value=[['Not', 0, len(text), 'kod teslimat cuma', '']]):
            self.assertEqual(len(passage.build(self.folder, [record]).passages), 1)
        self.assertEqual([row[1] for row in passage.build(self.folder, [record]).passages], ['Not', 'Not > Teslimat'])

    def test_checkpoint_updates_the_existing_topic_after_the_line(self):
        vault, state = self.folder / 'vault', self.folder / 'state'
        folder = vault / '🔮 850-Companion'
        folder.mkdir(parents=True)
        state.mkdir()
        (folder / 'Last-Session.md').write_text('# Son oturum\n', encoding='utf-8')
        threads = folder / 'Threads.md'
        threads.write_text('# Threads\n\n## Active Threads\n### Kurulum\n```npm test``` ile dene\n\n'
                           '### Yayın\n- eski adım\n\n## Closed Threads\n', encoding='utf-8')
        engine = sync.SyncEngine(vault, state)
        engine.sync()
        run_checkpoint(engine, vault, state, {'threads': [{'heading': 'Yayın', 'next_step': 'yeni adım'}]},
                       harness='claude', session='123456789012345678901234')
        text = threads.read_text(encoding='utf-8')
        self.assertEqual(text.count('### Yayın\n'), 1, text)
        self.assertIn('### Yayın\n- eski adım\n- yeni adım\n', text)


class LinkScanTest(unittest.TestCase):
    """The link readers of audit, doctor and graph check stay linear on a pasted array, ASCII art or a fuzz dump."""
    # Quadratic readers spend tens of seconds on this; linear ones a few milliseconds.
    RUN = 150_000
    LIMIT = 10.0
    HOSTILE = ('[' * RUN, '[a' * (RUN // 2), '[[' * (RUN // 2) + 'x', '[' * RUN + '](', '[[\n' * (RUN // 3),
               '[a](<' * (RUN // 5), '[a](' + '(' * RUN, '[a](' + 'x(' * (RUN // 2), '[a](' + '(x)' * (RUN // 3) + '(')

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-link-linear-')
        self.addCleanup(temporary.cleanup)
        self.vault = Path(temporary.name)

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(text.encode('utf-8'))

    def quick(self, call, *arguments):
        started = time.monotonic()
        result = call(*arguments)
        self.assertLess(time.monotonic() - started, self.LIMIT)
        return result

    def test_every_reader_finishes_and_still_finds_the_ordinary_links(self):
        pasted = '\n'.join(self.HOSTILE)
        self.write('notlar/Yapistirilan.md', f'# Yapistirilan\n\n{pasted}\n[[Var]] [[Yok Not]]\n')
        self.write('notlar/Var.md', '# Var\n\n[[Yapistirilan]]\n')
        self.write('AGENTS.md', f'# Talimat\n\n{pasted}\n[[Yok Not]] [r](docs/yok.md) [[Var]]\n')
        self.assertEqual(self.quick(audit.audit_memory, self.vault)['findings'], [])
        for line in self.HOSTILE:
            self.quick(audit._link_keys_from_body, line, 'notlar/Yapistirilan.md')
        dead = self.quick(references.check, self.vault)['dead']
        self.assertEqual(sorted(row['target'] for row in dead), ['Yok Not', 'docs/yok.md'])
        broken = [target for _, target in self.quick(graf.tara, self.vault)[1]]
        self.assertIn('Yok Not', broken)
        self.assertNotIn('Var', broken)

        dependents, ambiguous = self.quick(core.rejected_dependents, [
            {'id': 'eski', 'source': 'profil/eski.md', 'kind': 'inference',
             'validity': 'rejected', 'text': 'Synthetic.'},
            {'id': 'yapistirilan', 'source': 'notlar/yapistirilan.md', 'text': pasted},
            {'id': 'plan', 'source': 'notlar/plan.md', 'text': 'Rests on [a](../profil/eski.md).'}])
        self.assertEqual([(row['source'], row['link']) for row in dependents],
                         [('notlar/plan.md', '[a](../profil/eski.md)')])
        self.assertEqual(ambiguous, [])

    def test_ordinary_links_read_the_same(self):
        keys = core._link_keys({'text': '[p [q](r.md) ve [[eski|takma]]', 'source': 'notlar/a.md'})
        self.assertEqual(keys, [('[[eski|takma]]', 'eski'), ('[q](r.md)', 'notlar/r.md')])
        self.assertEqual([m.group(1) for m in references.WIKI.finditer('[[a]] [[[b]]] ![[c|d]] [[e\\|f]]')],
                         ['a', 'b', 'c|d', 'e\\|f'])
        text = '[a](b(c).md) [p [q](<r s.md>) ![i](j.png) [t](<u<v.md>)'
        self.assertEqual([m.group(1) for m in references.LINK.finditer(text)],
                         ['b(c).md', '<r s.md>', 'j.png', '<u<v.md>'])


if __name__ == '__main__':
    unittest.main()
