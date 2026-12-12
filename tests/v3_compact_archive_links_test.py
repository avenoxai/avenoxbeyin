"""Moved companion text keeps working relative links in the Arşiv/ subfolder; synthetic vault only.

The class test builds a few hundred documents from blocks whose Markdown meaning is known
(fences open and closed, code spans, comments, HTML, math, quotes, lists, tables, footnotes,
reference definitions, wikilinks, target forms) and checks the invariants of #1289/#1309 on
every one: only an inserted '../' before a real '../' or './' link target may differ from the moved
lines (D1), every rewritten link reaches the same path inside the vault (D2), and a plain
paragraph link is rewritten whenever the document has no construct that makes it unsure.
"""
from datetime import datetime, timezone
import os
from pathlib import Path
import posixpath
import random
import re
import sys
import tempfile
import time
import unittest
from urllib.parse import unquote

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_compact as compact
NOW = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
LINK = re.compile(r'\]\((<[^>]+>|[^\s)]+)\)')
RECORD = re.compile(r'<!-- beyin-compact-v1: \{[^\n]*"kind": "move"')


def handoff(newline):
    lines = ['# Handoff', '', '## 2026-10-01 09:00', 'OLD_PAYLOAD_UNIQUE',
             'Kaynak: [plan](../Projeler/Sentetik/Plan.md), [boşluklu](<../Projeler/Sentetik/Boş Not.md>), '
             '[yüzde](../Projeler/Sentetik%20Klasor/Not.md), [yerel](./Local.md)', '',
             '![yerel](<./Boş Not.md?x=1#Başlık> "Bir başlık") ve [çıplak](Local.md)', '',
             '[ref]: ../Projeler/Sentetik/Plan.md', '',
             'Dokunulmaz: [web](https://example.com/a.md) [[Wiki Not]] [bölüm](#baslik) `[kod](../kod.md)`', '',
             '```', '[çit](../cit.md)', '```', '',
             'Sentetik eski açıklama. ' * 180, '',
             '## 2026-10-26 09:00', 'NEW_PAYLOAD_UNIQUE']
    return newline.join(lines) + newline


class ArchiveLinkTest(unittest.TestCase):
    """The #1289 report: a real compaction, LF and CRLF."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='compact-links-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.state.mkdir()
        self.target = self.vault / '850-Companion'
        self.target.mkdir(parents=True)
        for rel in ('Projeler/Sentetik/Plan.md', 'Projeler/Sentetik/Boş Not.md', 'Projeler/Sentetik Klasor/Not.md',
                    '850-Companion/Local.md', '850-Companion/Boş Not.md'):
            (self.vault / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.vault / rel).write_text('x', encoding='utf-8', newline='\n')

    def run_case(self, newline):
        live = self.target / 'Last-Session.md'
        live.write_bytes(handoff(newline).encode('utf-8'))
        source_targets = [t for t in LINK.findall(handoff(newline)) if t.lstrip('<').startswith(('../Projeler', './'))]
        self.assertEqual(len(source_targets), 4)
        for target in source_targets:
            self.assertTrue((self.target / unquote(target.strip('<>'))).is_file(), target)
        self.assertEqual(compact.compact(self.vault, self.state, now=NOW)['status'], 'compacted')
        archive = self.target / 'Arşiv' / 'Last-Session-2026-10.md'
        raw = archive.read_bytes().decode('utf-8')
        self.assertIn('OLD_PAYLOAD_UNIQUE', raw)
        moved = [t for t in LINK.findall(raw) if 'Projeler' in t or t.endswith('./Local.md')]
        self.assertEqual(len(moved), len(source_targets), moved)
        for target, original in zip(moved, source_targets):
            resolved = (archive.parent / unquote(target.strip('<>'))).resolve()
            self.assertEqual(resolved, (self.target / unquote(original.strip('<>'))).resolve())
            self.assertTrue(resolved.is_file(), target)
        self.assertIn('![yerel](<.././Boş Not.md?x=1#Başlık> "Bir başlık") ve [çıplak](Local.md)', raw)
        # Out of scope or not a link: byte for byte as main wrote it.
        for kept in (newline + '[ref]: ../Projeler/Sentetik/Plan.md' + newline, '](https://example.com/a.md)',
                     '[[Wiki Not]]', '](#baslik)', '`[kod](../kod.md)`', newline + '[çit](../cit.md)' + newline):
            self.assertIn(kept, raw)
        if newline == '\r\n':
            self.assertNotIn('\n', raw.replace('\r\n', ''))
        # The move record still verifies: its sha256 covers the rewritten payload.
        moves, _ = compact._archive_history(self.target, 'Last-Session.md', self.vault)
        self.assertTrue(any('OLD_PAYLOAD_UNIQUE' in payload for payload, _ in moves.values()),
                        'move record did not verify')
        return live, archive

    def test_lf(self):
        self.run_case('\n')

    def test_crlf(self):
        self.run_case('\r\n')

    def test_leading_bom_does_not_hide_a_code_fence_from_the_link_scan(self):
        code = '~~~md\n\n[example](../code.md)\n\n~~~\n\n'
        paragraph = '[plain](../plain.md)\n'
        source = '\ufeff' + code + paragraph
        self.assertEqual(compact.relink_for_archive(code + paragraph, source, '850-Companion'),
                         code + '[plain](../../plain.md)\n')

    def test_retry_after_crash_reuses_the_rewritten_record(self):
        # The live note was not rewritten (crash after the archive write); an unrelated edit to the
        # card that stays live now makes the whole note unsure, so the payload would come out raw.
        live, archive = self.run_case('\n')
        live.write_bytes((handoff('\n') + '> ```\n').encode('utf-8'))
        self.assertEqual(compact.compact(self.vault, self.state, now=NOW)['status'], 'compacted')
        self.assertEqual(len(RECORD.findall(archive.read_text(encoding='utf-8'))), 1)
        self.assertNotIn('OLD_PAYLOAD_UNIQUE', live.read_text(encoding='utf-8'))

    def test_retry_reuses_record_from_before_dot_links_were_rewritten(self):
        live, archive = self.run_case('\n')
        source = compact._source(self.target, live.name, self.vault)
        moves, _ = compact._archive_history(self.target, live.name, self.vault)
        [(identity, (payload, _))] = moves.items()
        # In 3.24.0 the same line's '../' target was rebased, and './' targets stayed as written.
        legacy = payload.replace('.././', './')
        raw = archive.read_bytes().decode('utf-8')
        old_archive = raw.replace(compact._record('move', source, identity, payload, '\n'),
                                  compact._record('move', source, identity, legacy, '\n'), 1)
        self.assertNotEqual(old_archive, raw)
        archive.write_bytes(old_archive.encode('utf-8'))
        live.write_bytes(handoff('\n').encode('utf-8'))
        self.assertEqual(compact.compact(self.vault, self.state, now=NOW)['status'], 'compacted')
        self.assertEqual(archive.read_bytes(), old_archive.encode('utf-8'))
        self.assertNotIn('OLD_PAYLOAD_UNIQUE', live.read_text(encoding='utf-8'))


class Doc:
    """One generated document: lines plus the known meaning of every explicitly relative target."""

    def __init__(self, rng, depth):
        self.rng, self.depth, self.kinds, self.clean, self.count = rng, depth, {}, True, 0

    def dest(self, kind, ups=1, tail='.md'):
        # kind r: a plain-paragraph link that must be rewritten in a clean document; m: a real link
        # that may stay as written; n: not a link, or out of scope, and must stay byte for byte.
        self.count += 1
        token = f'Z{self.count:05d}'
        prefix = '../' * ups if ups else './'
        dest = prefix + self.rng.choice(['T/', 'Projeler/çğış-', 'Ö/🙂-']) + token + tail
        self.kinds[token] = ('n' if ups > self.depth else kind), dest
        return f'<{dest}>' if ' ' in dest else dest

    def r(self):
        rng = self.rng
        ups = rng.choice([0, 1, 1, self.depth, self.depth + 1])
        tail = rng.choice(['.md', '.md', '.md#Başlık', '.png', '%20x.md', ' boş.md', '.md?x=1'])
        return self.dest('r', ups, tail)

    def block(self):
        rng, r, d = self.rng, self.r, self.dest
        n = lambda: d('n', rng.choice([0, 1]))
        m = lambda: d('m')
        plain = [
            lambda: [f'Metin [a]({r()}) ve ![g]({r()}) son.'],
            lambda: [f'[başlıklı]({r()} "Başlık") ile [boşluk]( {r()} ) ve **[kalın]({r()})**.'],
            lambda: [f'Dış [w](https://example.com/{n()}) [s](T/{n()}.md) [d]({d("r", 0)}) [k](/{n()}.md) '
                     f'[ç](#{n()}) [o](obsidian://open?x={n()}) [p](mailto:{n()}@x.y) [e](<T/{n()} b.md>)'],
            lambda: [f'Kasa dışı [x]({d("n", self.depth + 1)}) [y](../%2E%2E/%2E%2E/{n()}.md) '
                     f'[z](..%2F{n()}.md) [a](../{n()}&amp;.md) [b](..\\{n()}.md)'],
            lambda: [f'- [ ] [görev]({r()})', f'- [x] {n()} değil, [bağlantı]({r()})'],
            lambda: [f'1. [bir]({r()})', f'10.  [on]({r()})', f'   - [iç]({r()})', f'  [devam]({r()})'],
            lambda: [f'## Başlık [h]({r()})'],
            lambda: [f'*[e]({r()})* ve _[f]({r()})_ ve ~~[g]({r()})~~ ve []({m()})'],
        ]
        risky = [
            lambda: [f'Kod `[c]({n()})` ve [yan]({m()})'],
            lambda: ['Çok satırlı `kod', f'[c]({n()})', 'biter` burada'],
            lambda: [f'<!-- [c]({n()}) --> sonra [x]({m()})'],
            lambda: ['<!--', '', f'[c]({n()})', '', '-->'],
            lambda: [f'Satır içi <!-- yorum', f'[c]({n()})', '--> son'],
            lambda: ['<div>', f'[c]({n()})', '</div>'],
            lambda: [f'<a href="{n()}">a</a> [x]({m()})'],
            lambda: ['<span title="', f'[c]({n()})', '">x</span>'],
            lambda: [f'<https://example.com/[a]({n()})>'],
            lambda: [f'https://example.com/[a]({n()}) ve www.example.com/[b]({n()})'],
            lambda: [f'| a | [b]({n()}) |', '| - | - |', f'| c | [d]({n()}) |'],
            lambda: [f'[^1]: dipnot [a]({n()})'],
            lambda: [f'Metin[^1] ve [a]({m()})'],
            lambda: [f'Satır içi ^[dipnot [a]({n()})]'],
            lambda: [f'[ref]: {n()}'],
            lambda: [f'[ref]: ../{n()}.md', f'"[a]({n()})"'],
            lambda: [f'[foo][bar]({n()})'],
            lambda: [f'[[{n()}]] ve [[Not|[a]({n()})]]'],
            lambda: [f'${"[a]"}({n()})$ fiyat'],
            lambda: [f'\\[a]({n()})', f'\\\\[b]({m()})'],
            lambda: [f'[![i]({m()})]({m()})'],
            lambda: [f'[x [a]({m()}) y]({n()})'],
            lambda: [f'[x]({m()} "başlık', f'[a]({n()}) sürüyor")'],
            lambda: ['[çok', f'satırlı]({m()})'],
            lambda: [f'> [alıntı]({m()})', f'> [!note] [b]({m()})'],
            lambda: [f'    [kod]({n()})'],
            lambda: [f'\t[kod]({n()})'],
            lambda: [f'-     [kod]({n()})'],
            lambda: [f'- madde', '', f'    [devam]({m()})'],
            lambda: [f'a | b [x]({m()})'],
            lambda: [f'a < b [x]({m()})'],
            lambda: ['```', f'[f]({n()})', '```'],
            lambda: ['~~~ md', f'[f]({n()})', '```', f'[g]({n()})', '~~~'],
            lambda: ['````', '```', f'[f]({n()})', '```', f'[g]({n()})', '````'],
            lambda: ['```js', '', f'[f]({n()})', '', '```'],
            lambda: [f'Önce [x]({m()})', '```', f'[f]({n()})', '```', f'sonra [y]({m()})'],
            lambda: ['```a`b', f'[f]({n()})'],
            # The same line inside a fence and outside: it is rewritten nowhere.
            lambda: (lambda same: ['```', same, '```', '', 'Ayraç.', '', same])(f'[d]({n()})'),
        ]
        unsure = [  # constructs this change gives up on for the whole document
            lambda: ['> ```', f'> [f]({n()})', '> ```'],
            lambda: ['- madde', '', '  ```', f'  [f]({n()})', '  ```'],
            lambda: ['  ```', f'[f]({n()})', '  ```'],
            # `%%` and `$$` toggle: from the first one to the end of the file nothing is rewritten.
            lambda: ['$$', f'[a]({n()})', '$$'],
            lambda: ['$$', '', f'[a]({n()})', '', '$$'],
            lambda: [f'%%[a]({n()})%%'],
            lambda: ['%%', '', f'[a]({n()})', '', '%%'],
            lambda: ['<div>', '```', '</div>', f'[f]({n()})'],
            lambda: [f'Satır\rdevam [a]({m()})'],
            # The list item ends at the unindented line and closes its fence; the next ``` opens one.
            lambda: ['- madde', '  ```', f'  [f]({n()})', f'Ayraç [x]({m()})', '```', '', f'[g]({n()})', '', '```'],
            # Inside an HTML block ``` is not a fence, so the later ``` opens one.
            lambda: ['<div>', '```', '</div>', '', f'Ayraç [x]({m()})', '', '```', '', f'[g]({n()})', '', '```'],
            # Inside a comment ``` is not a fence either.
            lambda: ['<!--', '', '```', '', '-->', '', f'Ayraç [x]({m()})', '', '```', '', f'[g]({n()})', '', '```'],
            lambda: ['%%', '', '```', '', '%%', '', f'Ayraç [x]({m()})', '', '```', '', f'[g]({n()})', '', '```'],
            # A bare CR ends a line: the ``` after it opens a fence.
            lambda: ['Satır\r```', '', f'[g]({n()})', '', '```'],
        ]
        kind = rng.random()
        if kind < 0.45:
            return rng.choice(plain)()
        if kind < 0.93:
            return rng.choice(risky)()
        self.clean = False
        return rng.choice(unsure)()

    def build(self, newline):
        rng = self.rng
        blocks = []
        if rng.random() < 0.2:
            blocks.append(['---', f'link: "[a]({self.dest("n")})"', '---'])
        blocks.extend(self.block() for _ in range(rng.randint(1, 8)))
        tail = rng.random()
        if tail < 0.08:
            blocks.append(['```', f'[f]({self.dest("n")})', '', f'[g]({self.dest("n")})'])
        elif tail < 0.16:
            blocks.append(['<!-- açık', '', f'[f]({self.dest("n")})'])
        elif tail < 0.20:
            self.clean = False
            blocks.append(['%%', '', f'[f]({self.dest("n")})'])
        lines = []
        for block in blocks:
            lines.extend(block + ['', 'Ayraç.', ''])
        return newline.join(lines) + newline


class RelinkClassTest(unittest.TestCase):
    def check(self, seed, newline, folder):
        rng = random.Random(seed)
        depth = len(folder.split('/'))
        doc = Doc(rng, depth)
        source = doc.build(newline)
        lines = compact.LINE.findall(source)
        moved = ''.join(line for line in lines if rng.random() < 0.6) if rng.random() < 0.7 else source
        out = compact.relink_for_archive(moved, source, folder)
        normalized, rewritten = out, 0
        for token, (kind, inner) in doc.kinds.items():
            if token not in moved:
                continue
            added = '../' + inner
            if added in out and added not in moved:
                self.assertNotEqual(kind, 'n', (seed, inner, moved))
                path = unquote(re.split('[#?]', inner, maxsplit=1)[0])
                live = posixpath.normpath(folder + '/' + path)
                self.assertEqual(posixpath.normpath(folder + '/Arşiv/' + '../' + path), live)
                self.assertFalse(live.startswith('..'), (seed, inner))
                normalized = normalized.replace(added, inner)
                rewritten += 1
            elif kind == 'r' and doc.clean:
                self.fail(('plain link not rewritten', seed, inner, moved))
        self.assertEqual(normalized, moved, seed)
        self.assertTrue(compact._relink_variant(out, moved, folder))
        return rewritten

    def test_generated_documents_keep_d1_and_d2(self):
        rewritten = cases = 0
        for seed in range(320):
            for newline, folder in (('\n', '850-Companion'), ('\r\n', 'İş/Companion')):
                with self.subTest(seed=seed, newline=repr(newline)):
                    rewritten += self.check(seed, newline, folder)
                    cases += 1
        self.assertGreaterEqual(cases, 600)
        self.assertGreater(rewritten, 500)

    def test_false_opening_of_one_kind_does_not_hide_a_real_one(self):
        cases = (
            'Kod: `<!--`\n\n<pre>\n`-->`\n\n[plan](../Projeler/Plan.md)\n',
            'Fiyat `$$` kodu\n<!--\n`$$`\n\n[plan](../Projeler/Plan.md)\n\n-->\n',
            'Fiyat `$$` kodu\n\n<pre>\n`$$`\n\n[plan](../Projeler/Plan.md)\n',
            '`$$`\n\n<script>\n`$$`\n\n[plan](../Projeler/Plan.md)\n',
            'Yorum için `%%` yaz.\n\n%%\n\n[plan](../Projeler/Plan.md)\n\n%%\n',
            '---\nt: "50%%"\n---\n\n%%\n\n[plan](../Projeler/Plan.md)\n\n%%\n',
            'Metin.\n\n    %%\n\n%%\n\n[plan](../Projeler/Plan.md)\n\n%%\n',
        )
        for source in cases:
            for text in (source, source.replace('\n', '\r\n')):
                self.assertEqual(compact.relink_for_archive(text, text, '850-Companion'), text, repr(text))

    def test_rewrites_only_the_outer_link_destination(self):
        source = '[bare](bare.md "örnek [x](./local.md)") [dot](./real.md "örnek [y](../parent.md)")\n'
        expected = source.replace('](./real.md ', '](.././real.md ')
        self.assertEqual(compact.relink_for_archive(source, source, '850-Companion'), expected)

    def test_a_lazy_quote_continuation_is_not_a_plain_paragraph(self):
        for newline in ('\n', '\r\n'):
            for start in ('> Quote', '- > Quote', '1. > Quote'):
                source = newline.join((start, '[quoted](./example.md)', '', '[plain](./here.md)', ''))
                expected = source.replace('](./here.md)', '](.././here.md)')
                self.assertEqual(compact.relink_for_archive(source, source, '850-Companion'), expected)

    def test_dot_targets_keep_the_existing_vault_boundary(self):
        source = '[x](./../../outside.md) [y](<./%2e%2e/%2e%2e/out.md>) [z](./a%5Cb.md) [ok](./here.md)\n'
        expected = source.replace('](./here.md)', '](.././here.md)')
        self.assertEqual(compact.relink_for_archive(source, source, '850-Companion'), expected)

    def test_large_adversarial_input_stays_fast(self):
        size = 1 << 20
        for unit in ('[', '[a](', '](../', '[a](../', '<!--', '`', '- ', '$$', '%%', '> ```\n', '```\n',
                     '[a](../b)\n', '[a](./b)\n', '[a](./', '\n', ' ', '1. 1. ', '![', '[a](' + ' ' * (size - 6) + 'x\n'):
            text = (unit * (size // len(unit) + 1))[:size]
            text += '\n[a](../b)\n'  # a payload without '](' would skip the scan
            took = []
            for _ in range(2):
                started = time.perf_counter()
                compact.relink_for_archive(text, text, '850-Companion')
                took.append(time.perf_counter() - started)
            # Linear scans take well under a second; a quadratic one takes minutes (5 s leaves room for slow runners).
            self.assertLess(min(took), 5.0, repr(unit))


if __name__ == '__main__':
    unittest.main()
