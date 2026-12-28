"""Archive links keep their targets. Code, quoted examples and ambiguous text stay intact (#1289, #1309)."""
from datetime import datetime, timezone
import posixpath
import re
import time
import unittest
from urllib.parse import unquote

from v3_compact_archive_guard_test import ArchiveFixture, compact_module as compact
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


class ArchiveLinkTest(ArchiveFixture):
    """The #1289 report: a real compaction, LF and CRLF."""

    def setUp(self):
        super().setUp()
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


class RelinkClassTest(unittest.TestCase):
    def test_protected_examples_remain_verbatim_even_if_only_one_line_moves(self):
        # Each @ stands for link syntax inside a construct where it must be left alone.
        samples = (
            '`@`', '`çok\n@\nsatır`', '<!-- @ -->', '<!--\n\n@\n\n-->', 'Not <!--\n@\n-->',
            '<div>\n@\n</div>', '<span title="\n@\n">', '<https://example.org/@>', 'www.example.org/@',
            '| a | @ |\n| - | - |', '[^1]: @', '^[dipnot @]', '[ref]: ../x.md\n"@"', '[foo]@',
            '[[Not|@]]', '$@$', '\\@', '[outer @](../x.md "title")', '[a](../x.md "başlık\n@ sürüyor")',
            '    @', '\t@', '-     @', '```\n@\n```', '~~~ md\n@\n```\n@\n~~~', '````\n```\n@\n```\n````',
            '```js\n\n@\n\n```', '```a`b\n@', '```\n@\n```\n\nAyraç.\n\n@', '> ```\n> @\n> ```',
            '- madde\n\n  ```\n  @\n  ```', '  ```\n@\n  ```', '$$\n\n@\n\n$$', '%%@%%', '%%\n\n@\n\n%%',
            '<div>\n```\n</div>\n@', '- madde\n  ```\n  @\nAyraç\n```\n\n@\n\n```',
            '<div>\n```\n</div>\n\n```\n\n@\n\n```', '<!--\n\n```\n\n-->\n\n```\n\n@\n\n```',
            '%%\n\n```\n\n%%\n\n```\n\n@\n\n```', 'Satır\r```\n\n@\n\n```',
            '---\nlink: "@"\n---', '```\n@\n\n@', '<!-- açık\n\n@', '%%\n\n@',
        )
        for sample in samples:
            for end, link in (('\n', '[x](../T/ö.md)'), ('\r\n', '[x](./T/ö.md)')):
                source = (sample + '\n').replace('@', link).replace('\n', end)
                for moved in (source, ''.join(line for line in source.splitlines(True) if link in line)):
                    with self.subTest(sample=sample, end=end, excerpt=moved != source):
                        self.assertEqual(compact.relink_for_archive(moved, source, '850-Companion'), moved)

    def test_only_explicit_links_inside_the_vault_move_up_one_level(self):
        samples = ('Metin @ ve !@ son.', '@ ve **@**.', '- [ ] @\n- [x] @', '1. @\n10.  @\n   - @\n  @',
                   '## Başlık @', '*@* ve _@_ ve ~~@~~')
        for folder, end in (('850-Companion', '\n'), ('İş/Companion', '\r\n')):
            for dest in ('./Ö/🙂.md', '../İş/ş.md#Başlık', '../a.png', '../T%20x.md', '../p.md?x=1', '../../a.md',
                         '../../../a.md', 'https://example.com/../a', 'T/../a.md', '/a.md', '#../a', 'mailto:../a@x.y',
                         'obsidian://open?x=../a', '../%2E%2E/%2E%2E/a', '..%2Fx', '../a&amp;.md', '..\\a'):
                for sample in samples:
                    link = f'[ç]({dest})'
                    source = (sample + '\n').replace('@', link).replace('\n', end)
                    inside = not posixpath.normpath(folder + '/' + unquote(dest)).startswith('..')
                    move = inside and dest.startswith(('./', '../')) and '&' not in dest
                    expected = source.replace('](', '](../') if move else source
                    with self.subTest(dest=dest, sample=sample, folder=folder):
                        self.assertEqual(compact.relink_for_archive(source, source, folder), expected)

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
        size = 1 << 17
        for unit in ('[', '[a](', '](../', '[a](../', '<!--', '`', '- ', '$$', '%%', '> ```\n', '```\n',
                     '[a](../b)\n', '[a](./b)\n', '[a](./', '\n', ' ', '1. 1. ', '![', '[a](' + ' ' * (size - 6) + 'x\n'):
            text = (unit * (size // len(unit) + 1))[:size]
            text += '\n[a](../b)\n'  # a payload without '](' would skip the scan
            started = time.process_time()
            compact.relink_for_archive(text, text, '850-Companion')
            self.assertLess(time.process_time() - started, 5.0, repr(unit[:20]))


if __name__ == '__main__':
    unittest.main()
