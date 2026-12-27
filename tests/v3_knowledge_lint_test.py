"""Tests for Obsidian-Native Knowledge Organization & Lint (RFC #368 P0-E)."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unicodedata
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3 as runtime
import beyin_v3_lint as linter
from v3_package_helpers import ScratchDirectory, inherited_env

CLI_SPEC = importlib.util.spec_from_file_location("beyin_cli", ROOT / "scripts/beyin_v3.py")
cli = importlib.util.module_from_spec(CLI_SPEC)
CLI_SPEC.loader.exec_module(cli)


class KnowledgeLintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / "vault"
        self.vault.mkdir()
        self.state = Path(self.tmp.name) / "state"
        self.state.mkdir()

    def moc_title(self, path):
        """The title generate_moc reads for one note."""
        return linter._note_title(path.stem, *linter._note_metadata(self.vault, path, include_content=True))

    def _owned_moc(self, extra=''):
        (self.vault / 'knowledge').mkdir(exist_ok=True)
        (self.vault / 'knowledge/a.md').write_text('# A', encoding='utf-8')
        target = self.vault / 'knowledge/MOC.md'
        target.write_text('Handwritten text\n' + linter.MOC_START_MARKER + '\nold\n' + linter.MOC_END_MARKER + '\n' + extra,
                          encoding='utf-8')
        return target

    def test_moc_refuses_concurrent_edit_after_snapshot(self):
        # Obsidian does not take the vault lock: it saves after the snapshot, while the
        # replacement is being prepared. The last check before the rename must see it.
        target = self._owned_moc()
        original_urandom = os.urandom  # the temporary file's name: asked for after the snapshot
        def editor_saves(*args, **kwargs):
            with open(target, 'a', encoding='utf-8') as handle:
                handle.write('Concurrent user text\n')
            return original_urandom(*args, **kwargs)
        with patch.object(os, 'urandom', editor_saves):
            with self.assertRaisesRegex(ValueError, 'changed'):
                linter.generate_moc(self.vault)
        text = target.read_text(encoding='utf-8')
        self.assertIn('Concurrent user text', text)
        self.assertIn('\nold\n', text)
        self.assertEqual([p.name for p in target.parent.iterdir() if p.name.startswith('.beyin')], [])

    @unittest.skipIf(os.name == 'nt', 'Windows cannot rename over an open file; only the pre-rename check applies')
    def test_moc_restores_in_place_save_inside_replace_window(self):
        target = self._owned_moc()
        original_replace = os.replace
        def editor_saves_then_rename(source, destination, *args, **kwargs):
            if Path(destination).resolve() == target.resolve():
                with open(target, 'a', encoding='utf-8') as handle:
                    handle.write('Window edit\n')
            return original_replace(source, destination, *args, **kwargs)
        with patch.object(os, 'replace', editor_saves_then_rename):
            with self.assertRaisesRegex(ValueError, 'restored'):
                linter.generate_moc(self.vault)
        self.assertIn('Window edit', target.read_text(encoding='utf-8'))
        self.assertEqual([p.name for p in target.parent.iterdir() if p.name.startswith('.beyin')], [])

    @unittest.skipIf(os.name == 'nt', 'Windows cannot rename over an open file; only the pre-rename check applies')
    def test_moc_waits_for_a_truncating_save_before_restoring(self):
        # The editor truncated the file inside the replace window and writes a moment later:
        # restoring the empty read would blank the user's note.
        target = self._owned_moc()
        saved = ('Handwritten text\n' + linter.MOC_START_MARKER + '\nold\n' + linter.MOC_END_MARKER
                 + '\nKaydedilen yeni satır\n').encode('utf-8')
        original_replace = os.replace
        editor = {}
        def editor_truncates_then_rename(source, destination, *args, **kwargs):
            if Path(destination).resolve() == target.resolve() and not editor:
                editor['handle'] = open(target, 'r+b')
                editor['handle'].truncate(0)
            return original_replace(source, destination, *args, **kwargs)
        def editor_finishes_write(seconds):
            handle = editor.get('handle')
            if handle is not None and not handle.closed:
                handle.write(saved)
                handle.close()
        with patch.object(os, 'replace', editor_truncates_then_rename), \
                patch.object(time, 'sleep', editor_finishes_write):
            with self.assertRaisesRegex(ValueError, 'restored'):
                linter.generate_moc(self.vault)
        self.assertEqual(target.read_bytes(), saved)

    def test_moc_never_rewrites_a_file_without_one_marker_pair(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/a.md').write_text('# A', encoding='utf-8')
        target = self.vault / 'knowledge/MOC.md'
        start, end = linter.MOC_START_MARKER, linter.MOC_END_MARKER
        for text in ('# Elle yazılmış harita\n- [[a]]\n',
                     f'{start}\nx\n{end}\n{start}\ny\n{end}\n',
                     f'{end}\nters\n{start}\n'):
            with self.subTest(text=text):
                target.write_text(text, encoding='utf-8')
                before = target.read_bytes()
                with self.assertRaisesRegex(ValueError, 'pair'):
                    linter.generate_moc(self.vault)
                self.assertEqual(target.read_bytes(), before)

    def test_moc_markers_shown_as_an_example_are_not_the_block(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/a.md').write_text('# A `kod', encoding='utf-8')
        target = self.vault / 'knowledge/MOC.md'
        start, end = linter.MOC_START_MARKER, linter.MOC_END_MARKER
        inline = f'PDF\u2028metni\x0cve dizin `{start}` ile `{end}` arasına yazılır.\n'
        fence = f'```markdown\n{start}\nburası üretilir\n{end}\n```\n'
        header = f'---\nnot: "{start} ile {end} arası"\n---\n'
        for text in (inline, fence, header + '# Harita\n'):
            with self.subTest(text=text, block=False):
                target.write_bytes(text.encode('utf-8'))
                with self.assertRaisesRegex(ValueError, 'pair'):
                    linter.generate_moc(self.vault)
                self.assertEqual(target.read_bytes(), text.encode('utf-8'))
            for newline in ('\n', '\r\n'):
                with self.subTest(text=text, newline=newline):
                    before = (text + '\n').replace('\n', newline).encode('utf-8')
                    after = (newline + inline + fence).replace('\r\n', '\n').replace('\n', newline).encode('utf-8')
                    target.write_bytes(before + (start + newline + 'eski' + newline + end).encode('utf-8') + after)
                    linter.generate_moc(self.vault)
                    data = target.read_bytes()
                    self.assertTrue(data.startswith(before) and data.endswith(after), data)
                    self.assertIn(b'knowledge/a.md', data)
                    self.assertEqual(linter.generate_moc(self.vault)['status'], 'unchanged')

    def test_moc_orders_equal_titles_the_same_on_every_disk(self):
        target = self._owned_moc()
        for name in ('toplanti-1', 'toplanti-2', 'toplanti-3'):
            (self.vault / f'knowledge/{name}.md').write_text('# Toplantı', encoding='utf-8')
        walk = os.walk
        written = []
        for reverse in (False, True):
            def ordered(*args, **kwargs):
                for root, dirs, files in walk(*args, **kwargs):
                    yield root, dirs, sorted(files, reverse=reverse)
            with patch.object(linter.os, 'walk', ordered):
                linter.generate_moc(self.vault)
            written.append(target.read_text(encoding='utf-8'))
        self.assertEqual(*written)

    def test_moc_without_changes_does_not_touch_the_file(self):
        target = self._owned_moc()
        self.assertEqual(linter.generate_moc(self.vault)['status'], 'updated')
        before = os.stat(target)
        self.assertEqual(linter.generate_moc(self.vault)['status'], 'unchanged')
        after = os.stat(target)
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))

    def test_moc_keeps_bom_and_crlf_outside_the_block(self):
        target = self._owned_moc()
        head = '\ufeff# Başlık\r\nKullanıcı metni\r\n'.encode('utf-8')
        tail = '\r\nSon satır\r\n'.encode('utf-8')
        block = (linter.MOC_START_MARKER + '\r\nold\r\n' + linter.MOC_END_MARKER).encode('utf-8')
        target.write_bytes(head + block + tail)
        linter.generate_moc(self.vault)
        data = target.read_bytes()
        self.assertTrue(data.startswith(head))
        self.assertTrue(data.endswith(tail))
        self.assertIn(b'knowledge/a.md', data)
        self.assertNotIn(b'\n', data.replace(b'\r\n', b''))

    def test_moc_file_is_a_plain_markdown_name_in_a_regular_folder(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'projects/app').mkdir(parents=True)
        rules = self.vault / 'projects/app/Kurallar.md'
        rules.write_text('# Kurallar\n', encoding='utf-8')
        for name in ('../projects/app/Kurallar.md', 'sub/MOC.md', 'MOC.txt', '.MOC.md', ' MOC.md'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    linter.generate_moc(self.vault, 'knowledge', name)
        # Instruction, companion and rule file names are refused even where none exists yet.
        for name in ('CLAUDE.md', 'agents.md', 'GEMINI.md', 'Kurallar.md', 'rules.md', 'Soul.md', 'setup-ek.md'):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, 'reserved'):
                    linter.generate_moc(self.vault, 'projects/app' if name == 'Kurallar.md' else 'knowledge', name)
        self.assertEqual(sorted(path.name for path in (self.vault / 'knowledge').iterdir()), [])
        (self.vault / '.claude').mkdir()
        with self.assertRaises(ValueError):
            linter.generate_moc(self.vault, '.claude')
        self.assertEqual(rules.read_text(encoding='utf-8'), '# Kurallar\n')
        self.assertFalse((self.vault / '.claude/MOC.md').exists())

    def test_moc_link_titles_cannot_break_wikilinks(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/plan.md').write_text('# [Taslak] Plan | v2 ]]\n', encoding='utf-8')
        linter.generate_moc(self.vault)
        links = linter.extract_wikilinks((self.vault / 'knowledge/MOC.md').read_text(encoding='utf-8'))
        self.assertEqual([(link['file_target'], link['display']) for link in links],
                         [('knowledge/plan.md', 'Taslak Plan v2')])

    def test_links_inside_obsidian_comments_are_not_links(self):
        (self.vault / 'seen.md').write_text('# Seen', encoding='utf-8')
        (self.vault / 'hidden.md').write_text('# Hidden', encoding='utf-8')
        (self.vault / 'a.md').write_text(
            '%% [[gone]] [g](gone.md) [[hidden]] %% [[seen]]\n%%\n[[gone-too]]\n%% [[after]]\n'
            '`%%` [[coded]] `%%`\n```\n%%\n```\n[[fenced-after]]\n50 %% [[unpaired]]\n', encoding='utf-8')
        result = linter.lint_vault(self.vault)
        self.assertEqual([(link['target'], link['line']) for link in result['broken_links']],
                         [('after', 4), ('coded', 5), ('fenced-after', 9), ('unpaired', 10)])
        self.assertIn('hidden.md', result['orphans'])
        self.assertNotIn('seen.md', result['orphans'])

    def test_two_stray_percent_signs_hide_no_link_between_them(self):
        (self.vault / 'seen.md').write_text('# Seen', encoding='utf-8')
        (self.vault / 'a.md').write_text(
            'Kur 50%% [[x]]\n[[gone]] [[seen]]\nFaiz 20%% [[y]]\n%% [[hidden]] %%\n[[z]]\n', encoding='utf-8')
        result = linter.lint_vault(self.vault)
        self.assertEqual([link['target'] for link in result['broken_links']], ['x', 'gone', 'y', 'z'])
        self.assertNotIn('seen.md', result['orphans'])

    def test_atx_heading_links_accept_up_to_three_leading_spaces(self):
        (self.vault / 'b.md').write_text(' ## One\n\n   ## Two Words\n\n    ## Code\n   ##Broken\n', encoding='utf-8')
        (self.vault / 'a.md').write_text('[[b#One]] [Two](b.md#two-words) [[b#Code]] [[b#Broken]]', encoding='utf-8')
        broken = linter.lint_vault(self.vault)['broken_links']
        self.assertEqual({link['raw'] for link in broken}, {'[[b#Code]]', '[[b#Broken]]'})

    def test_masked_inline_code_is_not_heading_indentation(self):
        (self.vault / 'b.md').write_text('`C`# Dili\n\n`a`## Notlar\n\n  ## Use `x` now\n## Var Olan\n', encoding='utf-8')
        (self.vault / 'a.md').write_text('[[b#Dili]] [[b#Notlar]] [[b#Use `x` now]] [[b#Var Olan]]', encoding='utf-8')
        broken = linter.lint_vault(self.vault)['broken_links']
        self.assertEqual({link['raw'] for link in broken}, {'[[b#Dili]]', '[[b#Notlar]]'})

    def test_block_links_resolve_to_block_ids(self):
        (self.vault / 'b.md').write_text('Sonuç burada. ^olcum-1\n\n- madde\n\n^Liste\n\n2^10 ve a^b\n\n`kod ^satirici`\n\n'
                                         '```\nörnek ^kod\n```\n', encoding='utf-8')
        (self.vault / 'a.md').write_text('[[b#^olcum-1]] ![[b#^liste]] [Ölçüm](b.md#^olcum-1)', encoding='utf-8')
        result = linter.lint_vault(self.vault)
        self.assertEqual((result['status'], result['broken_links'], result['orphans']), ('ok', [], []))
        (self.vault / 'a.md').write_text('[[b#^yok]] [[b#^10]] [[b#^b]] [[b#^kod]] [[b#^satirici]] [Yok](b.md#^yok)', encoding='utf-8')
        self.assertEqual(linter.lint_vault(self.vault)['broken_links_count'], 6)

    def test_heading_link_needs_the_heading_on_one_line(self):
        (self.vault / 'b.md').write_text('#\nMissing\n## Var Olan\n', encoding='utf-8')
        (self.vault / 'a.md').write_text('[[b#Missing]] [[b#Var Olan]]', encoding='utf-8')
        result = linter.lint_vault(self.vault)
        self.assertEqual([link['raw'] for link in result['broken_links']], ['[[b#Missing]]'])

    def test_heading_links_as_obsidian_writes_them(self):
        (self.vault / 'b.md').write_text('## Karar: fiyat sabit\n## 2026-12-25 · 14:30\n## [[c]] görüşmesi\n'
                                         '## Plan A | B\n## Notlar\n', encoding='utf-8')
        (self.vault / 'c.md').write_text('[[b]]\n', encoding='utf-8')
        (self.vault / 'a.md').write_text('[[b#Karar fiyat sabit]] [[b#Karar: fiyat sabit]] [[b#2026-12-25 · 14 30]] '
                                         '[[b#c görüşmesi]] [[b#Plan A B]] [Karar](b.md#Karar%20fiyat%20sabit)',
                                         encoding='utf-8')
        self.assertEqual(linter.lint_vault(self.vault)['broken_links'], [])
        (self.vault / 'a.md').write_text('[[b#Karar fiyat]] [[b#Kararfiyat sabit]] [[b#^Notlar]]', encoding='utf-8')
        self.assertEqual(linter.lint_vault(self.vault)['broken_links_count'], 3)

    def test_inline_code_in_a_heading_survives_the_link_cleanup(self):
        (self.vault / 'b.md').write_text('## Komut: `lint` çalıştır\n## Adım `a:b` sonra\n', encoding='utf-8')
        (self.vault / 'a.md').write_text('[[b#Komut `lint` çalıştır]] [[b#Komut: `lint` çalıştır]] '
                                         '[[b#Adım `a b` sonra]]', encoding='utf-8')
        self.assertEqual(linter.lint_vault(self.vault)['broken_links'], [])
        # A link that leaves the code out does not open in Obsidian.
        (self.vault / 'a.md').write_text('[[b#Komut çalıştır]] [[b#Adım sonra]] [[b#`a`, `b`#`c`]]', encoding='utf-8')
        self.assertEqual(linter.lint_vault(self.vault)['broken_links_count'], 3)

    def test_table_row_escaped_alias_pipe_is_not_part_of_the_target(self):
        # Obsidian writes [[note#heading\|alias]] inside a table so the pipe does not split the cell.
        (self.vault / 'b.md').write_text('## Var Olan\n', encoding='utf-8')
        (self.vault / 'a.md').write_text('| a | b |\n|---|---|\n| [[b\\|kisa]] | [[b#Var Olan\\|bölüm]] |\n'
                                         '| [[b#Missing\\|yok]] | x |\n'
                                         '| [[b#Var Olan\\\\\\|üç]] | x |\n', encoding='utf-8')
        links = linter.extract_wikilinks((self.vault / 'a.md').read_text(encoding='utf-8'))
        self.assertEqual([(link['file_target'], link['heading'], link['display']) for link in links[:3]],
                         [('b', None, 'kisa'), ('b', 'Var Olan', 'bölüm'), ('b', 'Missing', 'yok')])
        # Only the one escape character goes: three backslashes do not reach the bare heading.
        result = linter.lint_vault(self.vault)
        self.assertEqual([link['raw'] for link in result['broken_links']],
                         ['[[b#Missing\\|yok]]', '[[b#Var Olan\\\\\\|üç]]'])

    def test_turkish_uppercase_archive_folder_is_skipped(self):
        for source in ('knowledge/ARŞİV/eski.md', 'knowledge/Arşiv/eski2.md', 'knowledge/güncel.md'):
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# ' + Path(source).stem, encoding='utf-8')
        linter.generate_moc(self.vault)
        text = (self.vault / 'knowledge/MOC.md').read_text(encoding='utf-8')
        self.assertIn('güncel', text)
        self.assertNotIn('eski', text)

    def test_official_template_archive_folder_is_skipped(self):
        for source, text in (('📦 900-Archive/eski/x.md', '# Eski\n[[yok-olan]]\n'),
                             ('2024_Arşivler/y.md', '# Eski2\n[[yok-olan]]\n'),
                             ('knowledge/archive-araçları.md', '# Araç notu\n'),
                             ('knowledge/a.md', '# A\n[[archive-araçları]]\n')):
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        result = linter.lint_vault(self.vault)
        self.assertEqual((result['status'], result['scanned_files_count']), ('ok', 2))
        linter.generate_moc(self.vault, '.', 'Harita.md')
        text = (self.vault / 'Harita.md').read_text(encoding='utf-8')
        self.assertIn('Araç notu', text)
        self.assertNotIn('Eski', text)

    def test_moc_headings_keep_turkish_letters(self):
        for source in ('knowledge/iş-planı/a.md', 'knowledge/KİŞİSEL/b.md'):
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# Not\n', encoding='utf-8')
        linter.generate_moc(self.vault, 'knowledge/iş-planı', 'Harita.md')
        self.assertTrue((self.vault / 'knowledge/iş-planı/Harita.md').read_text(encoding='utf-8')
                        .startswith('# Knowledge/iş planı '))
        linter.generate_moc(self.vault)
        headings = [line for line in (self.vault / 'knowledge/MOC.md').read_text(encoding='utf-8').splitlines()
                    if line.startswith('### ')]
        self.assertEqual(headings, ['### İş planı', '### KİŞİSEL'])

    def test_a_lower_cased_turkish_capital_i_sorts_as_i(self):
        # 'İ'.lower() in Python and JavaScript is an i and a combining dot, not one letter.
        from beyin_v3_index import turkish_order
        words = ['ışık', 'İğde'.lower(), 'ikaz', 'İzmir'.lower(), 'jandarma']
        self.assertEqual(sorted(reversed(words), key=turkish_order), words)

    def test_moc_follows_the_turkish_alphabet(self):
        words = ['2027', 'Ada', 'Çilek', 'Demir', 'Işık', 'İzmir', 'Kâğıt', 'Kahve', 'Öneri', 'Şeker', 'Üzüm', 'Zeytin', 'Éclair']
        for number, word in enumerate(reversed(words)):
            for source, title in ((f'knowledge/{word}/a.md', 'Not'), (f'knowledge/liste/{number:02}.md', word)):
                path = self.vault / source
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f'# {title}\n', encoding='utf-8')
        for name in ('ikinci', 'birinci'):  # one title twice: the path decides, not the order on disk
            (self.vault / f'knowledge/liste/{name}.md').write_text('# aynı\n', encoding='utf-8')
        linter.generate_moc(self.vault)
        lines = (self.vault / 'knowledge/MOC.md').read_text(encoding='utf-8').splitlines()
        headings = [line[4:] for line in lines if line.startswith('### ')]
        self.assertEqual(headings, words[:8] + ['Liste'] + words[8:])
        listed = [line[len('- [[knowledge/liste/'):-2].split('|') for line in lines if 'knowledge/liste/' in line]
        self.assertEqual([title for _, title in listed], ['2027', 'Ada', 'aynı', 'aynı'] + words[2:])
        self.assertEqual([name for name, title in listed if title == 'aynı'], ['birinci.md', 'ikinci.md'])

    def test_lint_lists_are_bounded_but_counts_are_complete(self):
        for index in range(linter.LINT_REPORT_LIMIT + 5):
            (self.vault / f'n{index:03}.md').write_text(f'# {index}\n[[{"y" * 400}{index}]]\n', encoding='utf-8')
        result = linter.lint_vault(self.vault)
        self.assertEqual((result['orphan_count'], result['broken_links_count']),
                         (linter.LINT_REPORT_LIMIT + 5, linter.LINT_REPORT_LIMIT + 5))
        self.assertEqual(len(result['orphans']), linter.LINT_REPORT_LIMIT)
        self.assertEqual(len(result['broken_links']), linter.LINT_REPORT_LIMIT)
        self.assertEqual(result['truncated'], {'broken_links': 5, 'orphans': 5})
        self.assertTrue(all(len(link['raw']) <= linter.MAX_RAW_LINK_CHARS for link in result['broken_links']))

    def test_lint_folder_counts_include_findings_beyond_list_limit(self):
        for index in range(105):
            path = self.vault / 'capture' / f'n{index:03}.md'
            path.parent.mkdir(exist_ok=True)
            path.write_text('# Card\n[[missing]]\n', encoding='utf-8')
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/a.md').write_text('# A\n[[b]]', encoding='utf-8')
        (self.vault / 'knowledge/b.md').write_text('# B', encoding='utf-8')
        (self.vault / 'root.md').write_text('# Root', encoding='utf-8')
        (self.vault / 'secret.md').write_text('---\nvisibility: private\n---\n[[hidden]]', encoding='utf-8')
        report = linter.lint_vault(self.vault)
        self.assertEqual(report['folder_counts'], [
            {'folder': 'capture', 'broken_links': 105, 'orphans': 105, 'unlinked': 0},
            {'folder': '.', 'broken_links': 0, 'orphans': 1, 'unlinked': 0},
            {'folder': 'knowledge', 'broken_links': 0, 'orphans': 0, 'unlinked': 1},
        ])
        for category, count in (('broken_links', 'broken_links_count'), ('orphans', 'orphan_count'),
                                ('unlinked', 'unlinked_count')):
            self.assertEqual(sum(row[category] for row in report['folder_counts']), report[count])
        scoped = linter.lint_vault(self.vault, 'knowledge')
        self.assertEqual(scoped['folder_counts'], [
            {'folder': 'knowledge', 'broken_links': 0, 'orphans': 0, 'unlinked': 1}])

    def test_lint_folder_counts_are_bounded_and_remainder_is_exact(self):
        for index in range(105):
            path = self.vault / f'f{index:03}' / 'note.md'
            path.parent.mkdir()
            path.write_text('# Note\n[[missing]]', encoding='utf-8')
        report = linter.lint_vault(self.vault)
        self.assertEqual(len(report['folder_counts']), 100)
        self.assertEqual(report['folder_counts'][0]['folder'], 'f000')
        self.assertEqual(report['folder_counts'][-1]['folder'], 'f099')
        self.assertEqual(report['folder_counts_remaining'],
                         {'folders': 5, 'broken_links': 5, 'orphans': 5, 'unlinked': 0})

    def test_installed_lint_returns_folder_counts(self):
        from v3_package_helpers import install, isolated_env
        env = isolated_env(Path(self.tmp.name) / 'home')
        proc = install(self.vault, self.state, env)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
        target = self.vault / 'knowledge/summary-fixture'
        target.mkdir(parents=True, exist_ok=True)
        (target / 'note.md').write_text('# Note\n[[missing]]\n[[also-missing]]', encoding='utf-8')
        proc = subprocess.run([sys.executable, str(self.vault / 'beyin.py'),
                               '--json', 'lint', '--folder', 'knowledge/summary-fixture'],
                              env=env, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
        report = json.loads(proc.stdout)
        self.assertEqual(report['folder_counts'], [
            {'folder': 'knowledge/summary-fixture', 'broken_links': 2, 'orphans': 1, 'unlinked': 0}])
        self.assertNotIn('folder_counts_remaining', report)

    def test_wikilink_scan_stays_linear_on_adversarial_lines(self):
        import time
        for line in ('[[' + 'a' * 200000, '[[a' * 70000, '[[' + 'a|' * 100000, '![[' * 70000):
            started = time.monotonic()
            linter.extract_wikilinks(line + '\n' + line)
            self.assertLess(time.monotonic() - started, 5)

    def test_double_backtick_code_span_quotes_links_like_a_single_one(self):
        """``[[x]]`` is a code span in CommonMark and Obsidian; a lone ` opens nothing."""
        text = ('Write ``[[missing]]`` or ``[a](gone.md)`` like this.\n'
                'Span ``with ` inside [[also-code]]`` and `[[single-code]]`.\n'
                'Real [[real]] after an unclosed ` here.\n'
                'Mismatched `` [[real2]] ` runs stay text.\n')
        self.assertEqual([link['file_target'] for link in linter.extract_wikilinks(text)], ['real', 'real2'])
        self.assertEqual(linter.extract_markdown_links(text), [])

    def test_escaped_backtick_openers_and_literal_closers(self):
        cases = [
            (r'Escaped \`` [real](real.md) `` end.', True),
            (r'Code `` [inside](inside.md) \`` [real](real.md)', True),
            (r'Escaped \` [real](real.md) ` end.', True),
            (r'Even \\`` [inside](inside.md) `` end.', False),
            (r'Odd \`` [inside](inside.md) ` end.', False),
            (r'Plain ` [inside](inside.md) \` [real](real.md)', True),
        ]
        for line, expected in cases:
            with self.subTest(line=line):
                targets = linter.extract_markdown_links(line)
                self.assertEqual(len(targets), int(expected))
                if expected:
                    self.assertEqual(targets[0]['file_target'], 'real.md')
        self._write_notes(self.vault, {'knowledge/links.md': '\n'.join(line for line, _ in cases)})
        report = self._lint_cli()
        self.assertEqual({entry['target'] for entry in report['broken_links']}, {'real.md'})

    def test_inline_code_scan_stays_linear_on_adversarial_lines(self):
        import time
        for line in ('`' * 200000, '` ' * 100000, ''.join('`' * n + 'x' for n in range(1, 600)), '`` `' * 50000):
            started = time.monotonic()
            linter.extract_wikilinks(line + '\n' + line)
            self.assertLess(time.monotonic() - started, 5)

    def _lint_cli(self, *args):
        report, code = cli.main(['--vault', str(self.vault), '--state', str(self.state),
                                 'lint', *args], return_result=True)
        self.assertEqual(code, 0, report)
        return report

    def test_cli_lint_index_exclusions_preserve_graph_and_moc(self):
        from v3_package_helpers import snapshot
        self._write_notes(self.vault, {
            'capture/orphan.md': '# Orphan\n',
            'capture/source.md': '[[knowledge/target]] [[missing]]\n',
            'capture/target.md': '# Present\n',
            'capture/private.md': '---\nvisibility: private\n---\n# PrivateCanary\n',
            'knowledge/target.md': '# Target\n',
            'knowledge/source.md': '[[capture/target#Present]] [[capture/target#Absent]] '
                                   '[[capture/private]]\n',
            'daily/v3/day.md': '# Generated control\n',
            'knowledge/v3/outcomes.md': '# Generated control\n',
        })
        before = self._lint_cli()
        (self.state / 'index.json').write_text('{"excluded_dirs": ["capture"]}', encoding='utf-8')
        unchanged = snapshot(Path(self.tmp.name))
        after = self._lint_cli()
        self.assertEqual(snapshot(Path(self.tmp.name)), unchanged)
        for key in ('status', 'scanned_files_count', 'total_links_count',
                    'broken_links_count', 'broken_links'):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(after['scanned_files_count'], 7)
        self.assertEqual(after['total_links_count'], 5)
        self.assertEqual(after['broken_links_count'], 2)
        self.assertEqual(after['withheld_targets_count'], 1)
        self.assertEqual(after['orphans'], [])
        self.assertEqual(after['unlinked'], ['knowledge/source.md'])
        self.assertEqual((before['orphan_count'], after['orphan_count']), (1, 0))
        self.assertEqual((before['unlinked_count'], after['unlinked_count']), (2, 1))
        scoped = self._lint_cli('--folder', 'capture')
        self.assertEqual((scoped['scanned_files_count'], scoped['total_links_count'],
                          scoped['broken_links_count'], scoped['orphan_count'], scoped['unlinked_count']),
                         (3, 2, 1, 0, 0))
        self.assertEqual(scoped['folder_counts'], [
            {'folder': 'capture', 'broken_links': 1, 'orphans': 0, 'unlinked': 0}])
        self.assertNotIn('knowledge/target.md', self._lint_cli('--folder', 'knowledge')['orphans'])
        base = ['--vault', str(self.vault), '--state', str(self.state), 'moc', '--folder', 'capture']
        result, code = cli.main(base, return_result=True)
        self.assertEqual((code, result['indexed_notes_count']), (0, 3))
        moc = (self.vault / 'capture/MOC.md').read_bytes()
        self.assertIn(b'capture/orphan.md', moc)
        self.assertNotIn(b'PrivateCanary', moc)
        (self.state / 'index.json').unlink()
        result, code = cli.main(base, return_result=True)
        self.assertEqual((code, result['status']), (0, 'unchanged'))
        self.assertEqual((self.vault / 'capture/MOC.md').read_bytes(), moc)

    def test_cli_lint_index_exclusions_match_directory_names_at_any_depth(self):
        self._write_notes(self.vault, {
            'capture/a.md': '# A', 'projects/CAPTURE/b.md': '# B',
            'projects/KİŞİSEL/c.md': '# C', 'projects/Cafe\u0301/d.md': '# D',
            'capture-more/e.md': '# E', 'capture.md': '# Root name',
        })
        (self.state / 'index.json').write_text(
            json.dumps({'excluded_dirs': ['Capture', 'kişisel', 'Café']}), encoding='utf-8')
        report = self._lint_cli()
        self.assertEqual(report['scanned_files_count'], 6)
        self.assertEqual(report['orphans'], ['capture-more/e.md', 'capture.md'])
        self.assertEqual(report['orphan_count'], 2)

    def test_cli_lint_missing_invalid_and_builtin_exclusions_keep_report(self):
        from v3_package_helpers import snapshot
        self._write_notes(self.vault, {'capture/a.md': '# A', 'b.md': '[[capture/a]]'})
        before = self._lint_cli()
        for value in ('{', '{"excluded_dirs": ["capture", "projects/capture"]}',
                      '{"excluded_dirs": ["capture", "knowledge"]}',
                      '{"excluded_dirs": ["receipts", "node_modules", ".hidden"]}'):
            with self.subTest(config=value):
                (self.state / 'index.json').write_text(value, encoding='utf-8')
                unchanged = snapshot(Path(self.tmp.name))
                self.assertEqual(self._lint_cli(), before)
                self.assertEqual(snapshot(Path(self.tmp.name)), unchanged)
        (self.state / 'index.json').unlink()
        self.state.rmdir()
        self.assertEqual(self._lint_cli(), before)
        self.assertFalse(self.state.exists())

    def test_cli_lint_index_exclusions_precede_report_limits(self):
        for folder, count in (('capture', 105), ('kept', 101)):
            self._write_notes(self.vault, {
                f'{folder}/n{index:03}.md': '# Note\n[[missing]]' for index in range(count)})
        (self.state / 'index.json').write_text('{"excluded_dirs": ["capture"]}', encoding='utf-8')
        report = self._lint_cli()
        self.assertEqual((report['scanned_files_count'], report['total_links_count'],
                          report['broken_links_count'], report['orphan_count']), (206, 206, 206, 101))
        self.assertEqual(report['orphans'], [f'kept/n{index:03}.md' for index in range(100)])
        self.assertEqual(report['truncated'], {'broken_links': 106, 'orphans': 1})
        self.assertEqual(report['folder_counts'], [
            {'folder': 'kept', 'broken_links': 101, 'orphans': 101, 'unlinked': 0},
            {'folder': 'capture', 'broken_links': 105, 'orphans': 0, 'unlinked': 0},
        ])

    def test_installed_lint_uses_selected_state_exclusions(self):
        from v3_package_helpers import install, isolated_env, snapshot
        env = isolated_env(Path(self.tmp.name) / 'home')
        proc = install(self.vault, self.state, env)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
        self._write_notes(self.vault, {
            'capture/a.md': '# A', 'capture/b.md': '[[knowledge/target]]',
            'knowledge/target.md': '# Target',
        })
        command = [sys.executable, str(self.vault / 'beyin.py'), '--json']
        proc = subprocess.run(command + ['preferences', '--index-exclude-dir', 'capture'],
                              env=env, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
        unchanged = snapshot(Path(self.tmp.name))
        for state_args, expected in (([], (0, 0)),
                                     (['--state', str(Path(self.tmp.name) / 'other-state')], (1, 1))):
            with self.subTest(state_args=state_args):
                proc = subprocess.run(command + state_args + ['lint', '--folder', 'capture'],
                                      env=env, capture_output=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
                report = json.loads(proc.stdout)
                self.assertEqual((report['scanned_files_count'], report['total_links_count'],
                                  report['broken_links_count']), (2, 1, 0))
                self.assertEqual((report['orphan_count'], report['unlinked_count']), expected)
        self.assertEqual(snapshot(Path(self.tmp.name)), unchanged)

    def test_moc_omits_sensitive_archived_and_private_notes(self):
        for source, text in [('knowledge/public.md', '# Public'),
                             ('knowledge/secrets/secret.md', '# SecretCanary'),
                             ('knowledge/Arşiv/old.md', '# ArchiveCanary'),
                             ('knowledge/private-note.md', '---\nvisibility: private\n---\n# PrivateCanary')]:
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        linter.generate_moc(self.vault)
        result = (self.vault / 'knowledge/MOC.md').read_text()
        self.assertIn('Public', result)
        self.assertNotIn('Canary', result)

    def _write_notes(self, vault, notes):
        for source, text in notes.items():
            path = vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')

    def test_moc_never_copies_another_projects_titles_into_a_scoped_context(self):
        # Nested scopes: a MOC over knowledge/ must not carry knowledge/acme titles into a file
        # that another project's explicit context query receives (with and without shared_unscoped).
        notes = {'knowledge/acme/teklif.md': '---\ntitle: Acme birleşme teklifi 42 milyon\n---\nAcme birleşme teklifi gizli.\n',
                 'knowledge/beta/plan.md': '# Beta plan\nBeta birleşme teklifi planı.\n',
                 'knowledge/genel/g.md': '# Genel birleşme teklifi rehberi\nGenel birleşme teklifi notu.\n'}
        cases = (({'knowledge/acme': 'acme', 'knowledge/beta': 'beta'}, True, 'beta', 2,
                  ['knowledge/genel/g.md']),
                 ({'knowledge': 'general', 'knowledge/acme': 'acme'}, False, 'general', 1,
                  ['knowledge/beta/plan.md', 'knowledge/genel/g.md']))
        for index, (folders, shared, reader, other, listed) in enumerate(cases):
            with self.subTest(shared=shared):
                vault, state = Path(self.tmp.name) / f'scoped{index}', Path(self.tmp.name) / f'state{index}'
                vault.mkdir()
                state.mkdir()
                self._write_notes(vault, notes)
                (vault / runtime.PROJECT_SCOPES_FILE).write_text(
                    json.dumps({'folders': folders, 'shared_unscoped': shared}), encoding='utf-8')
                result = linter.generate_moc(vault)
                text = (vault / 'knowledge/MOC.md').read_text(encoding='utf-8')
                self.assertNotIn('Acme', text)
                self.assertEqual(sorted(link['file_target'] for link in linter.extract_wikilinks(text)), listed)
                self.assertEqual((result['status'], result['skipped']['other_scope']), ('created', other))
                # The acme MOC lists acme's own note and belongs to acme's scope only.
                linter.generate_moc(vault, 'knowledge/acme')
                self.assertIn('Acme birleşme teklifi 42 milyon',
                              (vault / 'knowledge/acme/MOC.md').read_text(encoding='utf-8'))
                answer, code = cli.main(['--vault', str(vault), '--state', str(state), 'context',
                                         '--project', reader, 'Acme birleşme teklifi'], return_result=True)
                self.assertEqual(code, 0, answer)
                self.assertTrue(answer['records'])
                self.assertNotIn('Acme birleşme', json.dumps(answer, ensure_ascii=False))

    def test_moc_follows_project_fields_visibility_and_trust(self):
        long_title = 'Uzun başlık ' * 40
        self._write_notes(self.vault, {
            'knowledge/a.md': '---\nproject: acme\n---\n# AcmeCanary\n',
            'knowledge/b.md': '# Ortak not\n',
            'knowledge/c.md': '---\nvisibility: public\n---\n# Açık not\n',
            'knowledge/d.md': '---\ntrust: untrusted\n---\n# UntrustedCanary\n',
            'knowledge/e.md': '---\nkind: preference\nstatus: rejected\n---\n# RejectedCanary\n',
            'knowledge/f.md': f'# {long_title}\n'})
        # No scope file: a project field alone decides, exactly as retrieval does.
        result = linter.generate_moc(self.vault)
        text = (self.vault / 'knowledge/MOC.md').read_text(encoding='utf-8')
        self.assertIn('Ortak not', text)
        self.assertIn('Açık not', text)
        self.assertNotIn('Canary', text)
        self.assertEqual(result['skipped'], {'other_scope': 1, 'narrower_visibility': 0, 'untrusted': 2,
                                            'local_only': 0, 'unlinkable': 0})
        self.assertTrue(all(len(link['display']) <= linter.MAX_MOC_TITLE_CHARS + 1
                            for link in linter.extract_wikilinks(text)))
        start, end = linter.MOC_START_MARKER, linter.MOC_END_MARKER
        # A public MOC lists only public notes; an acme MOC lists only acme's notes.
        (self.vault / 'knowledge/Herkese.md').write_text(f'---\nvisibility: public\n---\n{start}\n{end}\n', encoding='utf-8')
        linter.generate_moc(self.vault, 'knowledge', 'Herkese.md')
        text = (self.vault / 'knowledge/Herkese.md').read_text(encoding='utf-8')
        self.assertIn('Açık not', text)
        self.assertNotIn('Ortak not', text)
        (self.vault / 'knowledge/Acme.md').write_text(f'---\nproject: acme\n---\n{start}\n{end}\n', encoding='utf-8')
        result = linter.generate_moc(self.vault, 'knowledge', 'Acme.md')
        text = (self.vault / 'knowledge/Acme.md').read_text(encoding='utf-8')
        self.assertEqual(result['moc_scope'], 'acme')
        self.assertIn('AcmeCanary', text)
        self.assertNotIn('Ortak not', text)

    def test_moc_keeps_local_only_titles_out_of_a_remote_readable_map(self):
        self._write_notes(self.vault, {
            'knowledge/acik.md': '# Açık not\n',
            'knowledge/a.md': '---\nremote_allowed: false\n---\n# RemoteCanary\n',
            'knowledge/b.md': '---\nsensitivity: sensitive\n---\n# SensitiveCanary\n',
            'knowledge/Yerel/c.md': '# FolderCanary\n'})
        policy = self.vault / '.beyin-remote.json'
        policy.write_text('{"local_only_folders": ["knowledge/Yerel"]}', encoding='utf-8')
        result = linter.generate_moc(self.vault)
        target = self.vault / 'knowledge/MOC.md'
        text = target.read_text(encoding='utf-8')
        self.assertIn('Açık not', text)
        self.assertNotIn('Canary', text)
        self.assertEqual(result['skipped']['local_only'], 3)
        # A MOC that stays local itself still lists them.
        target.write_text('---\nremote_allowed: false\n---\n' + text, encoding='utf-8')
        self.assertEqual(linter.generate_moc(self.vault)['skipped']['local_only'], 0)
        before = target.read_bytes()
        self.assertEqual(before.count(b'Canary'), 3)
        # An unusable policy decides nothing: the file stays as it was.
        policy.write_text('{', encoding='utf-8')
        with self.assertRaises(ValueError):
            linter.generate_moc(self.vault)
        self.assertEqual(target.read_bytes(), before)

    def test_moc_asks_the_advisor_gate_and_corrects_an_older_map(self):
        # Jev never sends a daily/ session log, title included, so a map of the whole vault leaves it out too.
        self._write_notes(self.vault, {
            'daily/2026-12-24.md': '# DailyCanary\n',
            'knowledge/acik.md': '---\nhomepage_dependencies: x\n---\n# Açık not\n',
            'knowledge/sonra.md': '# LaterCanary\n'})
        result = linter.generate_moc(self.vault, '.')
        text = (self.vault / 'MOC.md').read_text(encoding='utf-8')
        self.assertIn('Açık not', text)
        self.assertNotIn('daily/', text)
        self.assertEqual(result['skipped']['local_only'], 1)
        # A map inside daily/ stays local with its folder.
        linter.generate_moc(self.vault, 'daily')
        self.assertIn('DailyCanary', (self.vault / 'daily/MOC.md').read_text(encoding='utf-8'))
        # A note that is kept local later leaves the map on the next run; the user's own text stays.
        target = self.vault / 'knowledge/MOC.md'
        linter.generate_moc(self.vault)
        text = target.read_text(encoding='utf-8')
        self.assertIn('LaterCanary', text)
        target.write_text('Kendi satırım\n' + text, encoding='utf-8')
        self._write_notes(self.vault, {'knowledge/sonra.md': '---\nremote_allowed: false\n---\n# LaterCanary\n'})
        self.assertEqual(linter.generate_moc(self.vault)['status'], 'updated')
        text = target.read_text(encoding='utf-8')
        self.assertTrue(text.startswith('Kendi satırım\n'))
        self.assertNotIn('LaterCanary', text)
        self.assertNotIn('sonra', text)

    def test_relative_links_and_missing_qualified_paths(self):
        for source in ['a/note.md', 'b/note.md', 'b/sub/source.md']:
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# Present', encoding='utf-8')
        result = linter.resolve_wikilink(self.vault, '../note', source_file='b/sub/source.md')
        self.assertEqual(result['resolved_path'], 'b/note.md')
        self.assertFalse(linter.resolve_wikilink(self.vault, 'missing/note')['exists'])

    def test_root_relative_and_partial_path_links_resolve_like_obsidian(self):
        for source, text in [('note.md', '# N'), ('a.md', '[[./note]]'),
                             ('knowledge/kavramlar/temel.md', '# T'), ('p/x.md', '[[kavramlar/temel]]'),
                             ('b/sub/source.md', '[[./note]] [[missing/temel]]')]:
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        result = linter.lint_vault(self.vault)
        self.assertEqual(sorted((link['source'], link['raw']) for link in result['broken_links']),
                         [('b/sub/source.md', '[[./note]]'), ('b/sub/source.md', '[[missing/temel]]')])
        self.assertNotIn('a.md', result['orphans'])
        self.assertNotIn('knowledge/kavramlar/temel.md', result['orphans'])

    def test_ambiguous_wikilinks_warn_without_changing_the_selected_edge(self):
        for name in ('a/plans/Plan.md', 'b/plans/Plan.md', 'c/plans/Plan.md'):
            note = self.vault / name
            note.parent.mkdir(parents=True)
            note.write_text('---\nvisibility: private\n---\n' if name.startswith('c/') else '# Plan', encoding='utf-8')
        (self.vault / 'start.md').write_text('[[Plan|next]]\n[[plans/Plan]]', encoding='utf-8')
        report = linter.lint_vault(self.vault)
        self.assertEqual(report['ambiguous_links_count'], 2)
        self.assertEqual(report['ambiguous_links'], [
            {'source': 'start.md', 'line': 1, 'target': 'Plan', 'candidate_count': 2},
            {'source': 'start.md', 'line': 2, 'target': 'plans/Plan', 'candidate_count': 2},
        ])
        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['broken_links_count'], 0)
        chosen = {linter.resolve_wikilink(self.vault, target, 'start.md')['resolved_path']
                  for target in ('Plan', 'plans/Plan')}
        self.assertEqual(set(report['orphans']), {'a/plans/Plan.md', 'b/plans/Plan.md'} - chosen)
        self.assertEqual(report['unlinked'], ['start.md'])

    def test_ambiguous_wikilinks_respect_exact_paths_and_visibility(self):
        for name in ('a/Guide.md', 'b/Guide.md', 'a/Only.md', 'b/Only.md'):
            note = self.vault / name
            note.parent.mkdir(exist_ok=True)
            note.write_text('---\nvisibility: private\n---\n' if name == 'b/Only.md' else '# Guide', encoding='utf-8')
        (self.vault / 'a/start.md').write_text('[[Guide]] [[b/Guide]] [[../b/Guide]] [[Only]]', encoding='utf-8')
        report = linter.lint_vault(self.vault)
        self.assertEqual(report['ambiguous_links_count'], 0)
        self.assertEqual(report['broken_links_count'], 0)

    def test_ambiguous_wikilinks_are_scoped_and_bounded(self):
        for name in ('a/Card.md', 'b/Card.md', 'outside.md', 'notes/start.md'):
            note = self.vault / name
            note.parent.mkdir(exist_ok=True)
            note.write_text('[[Card]]\n' * (linter.LINT_REPORT_LIMIT + 1), encoding='utf-8')
        report = linter.lint_vault(self.vault, 'notes')
        self.assertEqual(report['ambiguous_links_count'], linter.LINT_REPORT_LIMIT + 1)
        self.assertEqual(len(report['ambiguous_links']), linter.LINT_REPORT_LIMIT)
        self.assertEqual(report['truncated']['ambiguous_links'], 1)
        self.assertEqual(report['folder_counts'][0]['ambiguous_links'], linter.LINT_REPORT_LIMIT + 1)

    def test_attachments_resolve_by_name_and_dotted_note_names_stay_notes(self):
        for source, text in [('notlar/rapor.md', '![[diyagram.png]] [[belge.pdf]] ![[yok.png]] [[Sürüm v1.2]] '
                                                  '![[../ekler/diyagram.png]] [[diagram.png]]'),
                             ('notlar/Sürüm v1.2.md', '# Sürüm'), ('notlar/Sürüm v1.md', '# Eski'),
                             ('diagram.md', '# Not, resim değil')]:
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        for attachment in ('ekler/diyagram.png', 'dosyalar/belge.pdf', 'gizli/diagram.png'):
            path = self.vault / attachment
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'\x89PNG')
        result = linter.lint_vault(self.vault)
        # gizli/diagram.png exists in a folder lint does not list: withheld like a note there, not broken.
        self.assertEqual([link['raw'] for link in result['broken_links']], ['![[yok.png]]'])
        self.assertEqual(result['withheld_targets_count'], 1)
        self.assertNotIn('notlar/Sürüm v1.2.md', result['orphans'])
        self.assertIn('notlar/Sürüm v1.md', result['orphans'])
        self.assertIn('diagram.md', result['orphans'])

    def test_links_to_existing_files_that_lint_skips_are_withheld_not_broken(self):
        for relative in ('notlar/Codex.md', 'notlar/Setup.md', 'AGENTS.md', 'Arşiv/logo.png', 'Arşiv/Rapor v1.2.md',
                         'Faturalar/2026-12 elektrik.pdf'):
            path = self.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# Var\n', encoding='utf-8')
        note = self.vault / 'notlar/araçlar.md'
        existing = ('[[Codex]] [[notlar/Setup#Masa]] [[AGENTS]] [talimat](../AGENTS.md) ![[logo.png]] '
                    '![logo](../Arşiv/logo.png) [[Faturalar/2026-12 elektrik.pdf]] [[Rapor v1.2]]')
        note.write_text(existing, encoding='utf-8')
        result = linter.lint_vault(self.vault)
        self.assertEqual((result['status'], result['broken_links'], result['withheld_targets_count']), ('ok', [], 8))
        self.assertNotIn('elektrik', json.dumps(result, ensure_ascii=False))
        missing = ('[[Kodex]]', '![[amblem.png]]', '![logo](logo.png)', '[[Arşiv/elektrik.pdf]]')
        note.write_text(' '.join(missing), encoding='utf-8')
        result = linter.lint_vault(self.vault)
        self.assertEqual(sorted(link['raw'] for link in result['broken_links']), sorted(missing))
        self.assertEqual((result['broken_links_count'], result['withheld_targets_count']), (4, 0))
        # A map of the folder keeps listing these notes.
        linter.generate_moc(self.vault, 'notlar')
        self.assertIn('[[notlar/Codex.md|Var]]', (self.vault / 'notlar/MOC.md').read_text(encoding='utf-8'))

    def test_lint_folder_must_exist_inside_the_vault(self):
        (self.vault / 'knowledge').mkdir()
        for folder in ('knowlege', '..', '../elsewhere'):
            with self.subTest(folder=folder):
                with self.assertRaisesRegex(ValueError, 'not found'):
                    linter.lint_vault(self.vault, folder)
        self.assertEqual(linter.lint_vault(self.vault, 'knowledge/')['scanned_files_count'], 0)
        (self.vault / 'knowledge/a.md').write_text('# A', encoding='utf-8')
        self.assertEqual(linter.lint_vault(self.vault, 'knowledge/../knowledge')['scanned_files_count'], 1)

    def test_links_and_headings_inside_code_are_ignored(self):
        (self.vault / 'script.md').write_text('# Kurulum\n```bash\n# Install\nif [[ -f x ]]; then echo; fi\n```\n',
                                              encoding='utf-8')
        (self.vault / 'a.md').write_text('Kod `[[ -n "$x" ]]` ve [[script#Kurulum]] ama [[script#Install]]\n'
                                         '~~~\n[[yok]]\n~~~\n', encoding='utf-8')
        result = linter.lint_vault(self.vault)
        self.assertEqual([link['raw'] for link in result['broken_links']], ['[[script#Install]]'])
        self.assertEqual(result['total_links_count'], 2)

    def test_links_in_comments_and_nested_code_are_ignored(self):
        (self.vault / 'b.md').write_text('# B\n\n%%\n## Eski\n%%\n\nmetin <!-- ^gizli\n-->\n', encoding='utf-8')
        for text in ('%%\n[[yok]]\n\n[x](yok.md)\n%%', 'metin <!-- [[yok]] --> son', '- a\n    - b\n\n        ```md\n        [[yok]]\n        ```',
                     '- ```md\n  [[yok]]\n  ```', '> [!tip] Örnek\n> ```md\n> [[yok]]\n> ```',
                     '1. a\n  1. b\n    1. c\n       ```md\n       [[yok]]\n       ```',
                     '- a\n    - b\nsürüyor\n      ```md\n      [[yok]]\n      ```'):
            for newline in ('\n', '\r\n'):
                with self.subTest(text=text, newline=newline):
                    (self.vault / 'a.md').write_bytes(f'{text}\n\n[[b]] [[kayıp]]\n'.replace('\n', newline).encode())
                    result = linter.lint_vault(self.vault)
                    self.assertEqual([link['raw'] for link in result['broken_links']], ['[[kayıp]]'])
        (self.vault / 'a.md').write_text('[[b#Eski]] [[b#^gizli]]\n', encoding='utf-8')
        self.assertEqual(linter.lint_vault(self.vault)['broken_links_count'], 2)

    def test_links_below_code_and_in_indented_list_text_are_read(self):
        for text in ('- ```sh\n  x\n  ```\n- [[kayıp]]', '- a\n\n  [[kayıp]]', '- a\n\n    - [[kayıp]]', 'metin\n    [[kayıp]]',
                     '1. a\n  1. b\n    1. [[kayıp]]', '`%%` [[kayıp]] `%%`', '%% yarım\n\n[[kayıp]]',
                     '## Kişiler\n\t- [[kayıp]]', '## Kişiler\n\n    * [[kayıp]]',
                     '1. Kur:\n    ```bash\npip install x\n```\n\n[[kayıp]]', '- ```bash\n  pip\n\n[[kayıp]]\n\n```\nx\n```',
                     '%% not: güncelle\n[[kayıp]]\n```mermaid\n%% düğüm\n```', '> ```\n> x\n\n[[kayıp]]'):
            with self.subTest(text=text):
                self.assertEqual([link['raw'] for link in linter.extract_wikilinks(text)], ['[[kayıp]]'])

    def test_heading_links_are_compared_as_obsidian_writes_them(self):
        # A link cannot hold ":" or "#": picking "Toplantı: bütçe" in Obsidian writes [[b#Toplantı bütçe]].
        (self.vault / 'b.md').write_text(
            '# Toplantı: bütçe\n## C# ve F#\n## C#\n## `config` dosyası ##\n## **Önemli** <!-- kart -->\n## C:\\Temp notları\n'
            '# Kararlar\n## Kira\n### Ocak\n# Sonra\n## ???\n', encoding='utf-8')
        good = ('[[b#Toplantı bütçe]] [[b#Toplantı: bütçe]] [[b#C ve F]] [[b#C# ve F#]] [[b#C#]] [[b#config dosyası]] '
                '[[b#`config` dosyası]] [[b#Önemli]] [[b#**önemli**]] [[b#???]] [[b#C Temp notları]] '
                '[[b#Kararlar#Kira]] [[b#Kararlar#Ocak]] [[b#Kararlar#Kira#Ocak\\|x]] [t](b.md#Toplantı%20bütçe)')
        (self.vault / 'a.md').write_text(unicodedata.normalize('NFD', good), encoding='utf-8')
        self.assertEqual(linter.lint_vault(self.vault)['broken_links'], [])
        bad = '[[b#Toplantı]] [[b#toplantı-bütçe]] [[b#Sonra#Kira]] [[b#Kira#Kararlar]] [[b#Kararlar#Yok]] [[b#!!]]'
        (self.vault / 'a.md').write_text(bad, encoding='utf-8')
        self.assertEqual(' '.join(link['raw'] for link in linter.lint_vault(self.vault)['broken_links']), bad)

    def test_pasted_separators_do_not_shift_the_line_number(self):
        (self.vault / 'a.md').write_text('Slayttan\x0byapıştırılan\u2028metin\x0c\n[[yok]]\n', encoding='utf-8')
        self.assertEqual([link['line'] for link in linter.lint_vault(self.vault)['broken_links']], [2])

    def test_folder_lint_counts_external_backlinks_and_missing_embeds(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/a.md').write_text('# Present\n![[missing]]\n[[#Absent]]', encoding='utf-8')
        (self.vault / 'outside.md').write_text('[[knowledge/a]]', encoding='utf-8')
        result = linter.lint_vault(self.vault, 'knowledge')
        self.assertEqual(result['broken_links_count'], 2)
        self.assertNotIn('knowledge/a.md', result['orphans'])

    def test_moc_rejects_escape_and_preserves_external_file(self):
        (self.vault / 'knowledge').mkdir()
        outside = self.vault.parent / 'outside.md'
        outside.write_text('User text', encoding='utf-8')
        with self.assertRaises(ValueError):
            linter.generate_moc(self.vault, 'knowledge', '../../outside.md')
        self.assertEqual(outside.read_text(), 'User text')

    def test_moc_update_preserves_backslashes_in_titles(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/note.md').write_text('# C:\\Users\\Synthetic\n', encoding='utf-8')
        linter.generate_moc(self.vault)
        before = (self.vault / 'knowledge/MOC.md').read_text()
        linter.generate_moc(self.vault)
        self.assertEqual((self.vault / 'knowledge/MOC.md').read_text(), before)

    def test_extract_wikilinks(self):
        sample_text = """
# System Overview
This note links to [[Architecture]] and also [[Architecture|System Architecture]].
Here is an anchor link [[Architecture#Database]] and [[Architecture#Database|DB Schema]].
Here is an internal heading link: [[#Summary]].
Here is an embedded image: ![[diagram.png]].
And another link on line 8: [[Components/Auth]].
"""
        links = linter.extract_wikilinks(sample_text)
        self.assertEqual(len(links), 7)

        # 1. [[Architecture]]
        self.assertEqual(links[0]["file_target"], "Architecture")
        self.assertIsNone(links[0]["display"])
        self.assertIsNone(links[0]["heading"])
        self.assertFalse(links[0]["is_embed"])
        self.assertEqual(links[0]["line"], 3)

        # 2. [[Architecture|System Architecture]]
        self.assertEqual(links[1]["file_target"], "Architecture")
        self.assertEqual(links[1]["display"], "System Architecture")

        # 3. [[Architecture#Database]]
        self.assertEqual(links[2]["file_target"], "Architecture")
        self.assertEqual(links[2]["heading"], "Database")

        # 4. [[Architecture#Database|DB Schema]]
        self.assertEqual(links[3]["file_target"], "Architecture")
        self.assertEqual(links[3]["heading"], "Database")
        self.assertEqual(links[3]["display"], "DB Schema")

        # 5. [[#Summary]]
        self.assertEqual(links[4]["file_target"], "")
        self.assertEqual(links[4]["heading"], "Summary")

        # 6. ![[diagram.png]]
        self.assertEqual(links[5]["file_target"], "diagram.png")
        self.assertTrue(links[5]["is_embed"])

        # 7. [[Components/Auth]]
        self.assertEqual(links[6]["file_target"], "Components/Auth")
        self.assertEqual(links[6]["line"], 7)

    def test_resolve_wikilink(self):
        # Setup notes
        (self.vault / "knowledge/concepts").mkdir(parents=True)
        (self.vault / "knowledge/concepts/clean-code.md").write_text("# Clean Code", encoding="utf-8")
        (self.vault / "projects/app").mkdir(parents=True)
        (self.vault / "projects/app/main.md").write_text("# Main App", encoding="utf-8")
        (self.vault / "projects/app/local-note.md").write_text("# Local", encoding="utf-8")

        index = linter.build_vault_index(self.vault)

        # 1. Exact path
        res_exact = linter.resolve_wikilink(self.vault, "knowledge/concepts/clean-code.md", vault_index=index)
        self.assertTrue(res_exact["exists"])
        self.assertEqual(res_exact["resolved_path"], "knowledge/concepts/clean-code.md")

        # 2. Exact path without extension
        res_no_ext = linter.resolve_wikilink(self.vault, "knowledge/concepts/clean-code", vault_index=index)
        self.assertTrue(res_no_ext["exists"])
        self.assertEqual(res_no_ext["resolved_path"], "knowledge/concepts/clean-code.md")

        # 3. Parent-relative path
        res_rel = linter.resolve_wikilink(self.vault, "local-note", source_file="projects/app/main.md", vault_index=index)
        self.assertTrue(res_rel["exists"])
        self.assertEqual(res_rel["resolved_path"], "projects/app/local-note.md")

        # 4. Basename shortest path lookup
        res_basename = linter.resolve_wikilink(self.vault, "clean-code", vault_index=index)
        self.assertTrue(res_basename["exists"])
        self.assertEqual(res_basename["resolved_path"], "knowledge/concepts/clean-code.md")

        # 5. Nonexistent
        res_missing = linter.resolve_wikilink(self.vault, "nonexistent-doc", vault_index=index)
        self.assertFalse(res_missing["exists"])
        self.assertIsNone(res_missing["resolved_path"])

    def test_lint_vault_broken_links_and_orphans(self):
        # Setup notes
        (self.vault / "knowledge").mkdir(parents=True)
        (self.vault / "knowledge/note-a.md").write_text("# Note A\nLinks to [[note-b]].", encoding="utf-8")
        (self.vault / "knowledge/note-b.md").write_text("# Note B\nLinks to [[broken-target]].", encoding="utf-8")
        (self.vault / "knowledge/orphan.md").write_text("# Orphan Note\nNo links at all.", encoding="utf-8")
        (self.vault / "knowledge/unlinked.md").write_text("# Unlinked\nLinks to [[note-a]], but nobody links to it.", encoding="utf-8")

        report = linter.lint_vault(self.vault)
        self.assertEqual(report["status"], "issues_found")
        self.assertEqual(report["broken_links_count"], 1)
        self.assertEqual(report["broken_links"][0]["target"], "broken-target")
        self.assertEqual(report["broken_links"][0]["source"], "knowledge/note-b.md")
        self.assertEqual(report["broken_links"][0]["line"], 2)

        self.assertIn("knowledge/orphan.md", report["orphans"])
        self.assertIn("knowledge/unlinked.md", report["unlinked"])

    def test_lint_resolves_exact_receipt_links_without_scanning_receipts(self):
        # Generated daily and outcomes views link every entry as [[receipts/<sha256>.md]];
        # receipts stay outside the scan, yet an existing one is not a broken link.
        name = "a" * 64 + ".md"
        (self.vault / "receipts").mkdir()
        (self.vault / "receipts" / name).write_text("# Receipt\n", encoding="utf-8")
        (self.vault / "daily").mkdir()
        (self.vault / "daily/2026-01-02.md").write_text(
            "# Day\n[[receipts/" + name + "]]\n[[receipts/" + "b" * 64 + ".md]]\n[[" + "a" * 64 + "]]\n",
            encoding="utf-8")

        report = linter.lint_vault(self.vault)
        self.assertEqual(report["scanned_files_count"], 1)
        self.assertEqual(sorted(link["target"] for link in report["broken_links"]),
                         ["a" * 64, "receipts/" + "b" * 64 + ".md"])
        self.assertEqual(report["status"], "issues_found")
        self.assertEqual(report["broken_links_count"], 2)
        self.assertEqual(report["withheld_targets_count"], 0)
        self.assertNotIn("receipts/" + name, report["orphans"] + report["unlinked"])
        self.assertNotIn("daily/2026-01-02.md", report["orphans"])

    def test_receipt_fragments_never_read_receipt_bodies(self):
        name = 'a' * 64 + '.md'
        (self.vault / 'receipts').mkdir()
        receipt = self.vault / 'receipts' / name
        receipt.write_text('# Private marker\nDO_NOT_READ', encoding='utf-8')
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/day.md').write_text(
            '[[receipts/' + name + '#Private marker]]\n[[receipts/' + name + '#Missing marker]]',
            encoding='utf-8')
        original = Path.read_text
        def read(path, *args, **kwargs):
            self.assertNotEqual(path, receipt, 'receipt bodies must not be read for heading validation')
            return original(path, *args, **kwargs)
        with patch.object(Path, 'read_text', read):
            report = linter.lint_vault(self.vault)
        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['broken_links_count'], 0)
        self.assertEqual(report['scanned_files_count'], 1)
        self.assertNotIn('DO_NOT_READ', json.dumps(report))

    def test_lint_finds_no_broken_links_in_engine_written_receipt_views(self):
        (self.vault / "knowledge").mkdir()
        (self.vault / "knowledge/note.md").write_text("# Note\n", encoding="utf-8")
        base = ["--vault", str(self.vault), "--state", str(self.state)]
        _, code = cli.main(base + ["receipt", "--harness", "claude", "--event-id", "lint-receipt-view",
                                   "--summary", "Lint receipt link check.", "--ref", "knowledge/note.md"],
                           return_result=True)
        self.assertEqual(code, 0)
        _, code = cli.main(base + ["sync"], return_result=True)
        self.assertEqual(code, 0)
        views = [path for path in self.vault.rglob("*.md")
                 if "receipts" not in path.relative_to(self.vault).parts
                 and "[[receipts/" in path.read_text(encoding="utf-8")]
        self.assertTrue(views, "sync wrote no view linking a receipt")

        report = linter.lint_vault(self.vault)
        self.assertEqual([link for link in report["broken_links"] if link["target"].startswith("receipts/")], [])

    def test_lint_vault_clean_pass(self):
        (self.vault / "knowledge").mkdir(parents=True)
        (self.vault / "knowledge/alpha.md").write_text("# Alpha\nLinks to [[beta]].", encoding="utf-8")
        (self.vault / "knowledge/beta.md").write_text("# Beta\nLinks to [[alpha]].", encoding="utf-8")

        report = linter.lint_vault(self.vault)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["broken_links_count"], 0)
        self.assertEqual(report["orphan_count"], 0)

    def test_generate_moc_fresh_creation(self):
        (self.vault / "knowledge/concepts").mkdir(parents=True)
        (self.vault / "knowledge/concepts/solid.md").write_text("# SOLID Principles", encoding="utf-8")
        (self.vault / "knowledge/patterns").mkdir(parents=True)
        (self.vault / "knowledge/patterns/factory.md").write_text("---\ntitle: Factory Pattern\n---\n# Pattern Note", encoding="utf-8")

        res = linter.generate_moc(self.vault, "knowledge", "MOC.md")
        self.assertEqual(res["status"], "created")
        self.assertEqual(res["indexed_notes_count"], 2)

        moc_file = self.vault / "knowledge/MOC.md"
        self.assertTrue(moc_file.is_file())
        text = moc_file.read_text(encoding="utf-8")

        self.assertIn("# Knowledge — Map of Content (MOC)", text)
        self.assertIn("### Concepts", text)
        self.assertIn("[[knowledge/concepts/solid.md|SOLID Principles]]", text)
        self.assertIn("### Patterns", text)
        self.assertIn("[[knowledge/patterns/factory.md|Factory Pattern]]", text)
        self.assertIn(linter.MOC_START_MARKER, text)
        self.assertIn(linter.MOC_END_MARKER, text)

    def test_generate_moc_preserves_user_content(self):
        (self.vault / "projects/my-ws").mkdir(parents=True)
        (self.vault / "projects/my-ws/note1.md").write_text("# Module One", encoding="utf-8")

        moc_path = self.vault / "projects/my-ws/MOC.md"
        user_header = "# Handcrafted Project Dashboard\n\nCustom user guidance here.\n\n"
        user_footer = "\n\n## User Checklist\n- [x] Setup repository\n- [ ] Deploy"
        existing_moc = user_header + linter.MOC_START_MARKER + "\nold stale index\n" + linter.MOC_END_MARKER + user_footer
        moc_path.write_text(existing_moc, encoding="utf-8")

        # Run MOC update
        res = linter.generate_moc(self.vault, "projects/my-ws", "MOC.md")
        self.assertEqual(res["status"], "updated")

        new_text = moc_path.read_text(encoding="utf-8")
        self.assertTrue(new_text.startswith(user_header))
        self.assertTrue(new_text.endswith(user_footer))
        self.assertIn("[[projects/my-ws/note1.md|Module One]]", new_text)
        self.assertNotIn("old stale index", new_text)

    def test_cli_lint_and_moc_subcommands(self):
        (self.vault / "knowledge").mkdir(parents=True)
        (self.vault / "knowledge/doc1.md").write_text("# Doc 1\n[[doc2]]", encoding="utf-8")
        (self.vault / "knowledge/doc2.md").write_text("# Doc 2\n[[doc1]]", encoding="utf-8")

        # 1. Test CLI lint via cli.main
        res_lint, code_lint = cli.main(["--vault", str(self.vault), "--state", str(self.state), "lint"], return_result=True)
        self.assertEqual(code_lint, 0)
        self.assertEqual(res_lint["status"], "ok")
        self.assertEqual(res_lint["broken_links_count"], 0)

        # 2. Test CLI moc via subprocess
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts/beyin_v3.py"),
                "--vault", str(self.vault),
                "--state", str(self.state),
                "moc",
                "--folder", "knowledge",
            ],
            capture_output=True,
            text=True,
            check=True,
            env=inherited_env(),
        )
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["status"], "created")
        self.assertEqual(parsed["indexed_notes_count"], 2)
        self.assertTrue((self.vault / "knowledge/MOC.md").is_file())

    def test_missing_receipt_is_broken_and_existing_private_note_is_withheld(self):
        (self.vault / "receipts").mkdir(exist_ok=True)
        (self.vault / "knowledge").mkdir(exist_ok=True)
        (self.vault / "knowledge/link.md").write_text("[[receipts/missing.md]]", encoding="utf-8")
        report = linter.lint_vault(self.vault)
        self.assertEqual(report["status"], "issues_found")
        self.assertEqual(report["broken_links_count"], 1)
        self.assertEqual(report["withheld_targets_count"], 0)

        (self.vault / "inbox").mkdir(exist_ok=True)
        (self.vault / "inbox/secret.md").write_text("---\nvisibility: private\n---\nGizli.\n", encoding="utf-8")
        (self.vault / "knowledge/link.md").write_text("[[inbox/secret.md]]\n[[secret]]", encoding="utf-8")
        report = linter.lint_vault(self.vault)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["broken_links_count"], 0)
        self.assertEqual(report["withheld_targets_count"], 2)
        self.assertNotIn("secret", json.dumps(report))

        # Links to notes in archive folders must be counted as withheld targets, not broken (#915).
        archive_dir = self.vault / "Arşiv/Sohbetler"
        archive_dir.mkdir(parents=True, exist_ok=True)
        (archive_dir / "eski-oturum.md").write_text("# Eski Oturum\nArşiv notu.\n", encoding="utf-8")
        (self.vault / "knowledge/link.md").write_text(
            "[[Arşiv/Sohbetler/eski-oturum.md]]\n[[eski-oturum]]\n[Eski](/Arşiv/Sohbetler/eski-oturum.md)\n[EskiRel](../Arşiv/Sohbetler/eski-oturum.md)", encoding="utf-8")
        report = linter.lint_vault(self.vault)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["broken_links_count"], 0)
        self.assertEqual(report["withheld_targets_count"], 4)
        self.assertNotIn("eski-oturum", json.dumps(report))

    def test_lint_excludes_directories_correctly(self):
        # Create root vendor.md (should NOT be treated as a directory or excluded from orphans)
        (self.vault / "vendor.md").write_text("# Vendor Root File", encoding="utf-8")
        # Create an excluded directory vendor/ with an orphan note inside
        (self.vault / "vendor").mkdir(parents=True)
        (self.vault / "vendor/ignored.md").write_text("# Ignored Orphan", encoding="utf-8")
        # Configure state to exclude 'vendor' directory
        state_dir = self.state / "index"
        state_dir.mkdir(parents=True, exist_ok=True)
        # Write exclusions to state index or mock exclusions
        with patch("beyin_v3_index.exclusions", return_value=(frozenset({"vendor"}), set())):
            report = linter.lint_vault(self.vault, state=self.state)
        self.assertEqual(report["status"], "ok")
        # vendor.md should be in orphans because it has no links, whereas vendor/ignored.md is excluded
        orphans = report["orphans"]
        self.assertIn("vendor.md", orphans)
        self.assertNotIn("vendor/ignored.md", orphans)

    def test_markdown_links_graph_integration(self):
        (self.vault / "birinci.md").write_text("# Birinci\n[İkinci](ikinci.md)\n", encoding="utf-8")
        (self.vault / "ikinci.md").write_text("# İkinci\n[Birinci](birinci.md)\n", encoding="utf-8")
        result = linter.lint_vault(self.vault)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["orphan_count"], 0)
        self.assertEqual(result["unlinked_count"], 0)
        self.assertEqual(result["total_links_count"], 2)

    def test_markdown_anchor_suffix_collisions(self):
        self.assertEqual(linter._heading_anchors('# A\n# A\n# A-1\n# A\n'),
                         {'a', 'a-1', 'a-1-1', 'a-2'})
        self.assertEqual(linter._heading_anchors('# !!!\n'), set())

    def test_markdown_slug_alone_counts_as_graph_edge(self):
        self._write_notes(self.vault, {
            'source.md': '[guide](target.md#deployment-guide)',
            'target.md': '# Deployment Guide\n',
        })
        result = self._lint_cli()
        self.assertEqual(result['broken_links_count'], 0)
        self.assertNotIn('target.md', result['orphans'])
        self.assertNotIn('target.md', result['unlinked'])

    def test_markdown_anchor_unicode_lowercase_and_dotted_i_alias(self):
        self._write_notes(self.vault, {
            'source.md': '[Şifre](target%20note.md#şifre-yönetimi)\n'
                         '[İlk](target%20note.md#i%CC%87lk-kurulum)\n'
                         '[Alt](target%20note.md#ilk-kurulum)\n'
                         '[Tekrar](target%20note.md#i%CC%87lk-kurulum-1)\n'
                         '[Alt tekrar](target%20note.md#ilk-kurulum-1)\n'
                         '[IŞIK](target%20note.md#işik)\n'
                         '[Çıktı](target%20note.md#çıktı--sonuç)\n'
                         '[Straße](target%20note.md#stra%C3%9Fe-guide)\n'
                         '[Strasse](target%20note.md#strasse-guide)\n'
                         '[Yanlış tekrar](target%20note.md#strasse-guide-1)\n'
                         '[Noktasız](target%20note.md#ışık)\n'
                         '[[target note#İlk Kurulum]] [[target note#ilk-kurulum]]\n',
            'target note.md': '## Şifre Yönetimi\n## İlk Kurulum\n## İlk Kurulum\n'
                              '## IŞIK\n## Çıktı & Sonuç\n## Straße Guide\n## Strasse Guide\n',
        })
        result = self._lint_cli()
        self.assertEqual({(link['line'], link['type']) for link in result['broken_links']},
                         {(10, 'markdown'), (11, 'markdown'), (12, 'wikilink')})

    def test_markdown_heading_anchors_preserve_literal_wikilinks(self):
        self._write_notes(self.vault, {
            'source.md': '[guide](target.md#deployment-guide) '
                         '[literal](target.md#Deployment%20Guide) '
                         '[duplicate](target.md#deployment-guide-1) '
                         '[punctuation](target.md#release-notes-v20) '
                         '[[target#Deployment Guide]] [[target#deployment-guide]] '
                         '[missing](target.md#deployment-guide-2)',
            'target.md': '# Deployment Guide\n## Deployment Guide\n## Release Notes: v2.0!\n',
        })
        result = self._lint_cli()
        self.assertEqual(result['broken_links_count'], 2)
        self.assertEqual({link['raw'].strip() for link in result['broken_links']},
                         {'[[target#deployment-guide]]', '[missing](target.md#deployment-guide-2)'})
        self.assertNotIn('target.md', result['orphans'])
        self.assertNotIn('target.md', result['unlinked'])

    def test_markdown_anchor_keeps_inline_code_text_outside_fences(self):
        self._write_notes(self.vault, {
            'source.md': '[Kılavuz](target.md#use-beyin-lint-v20)\n'
                         '[Komut](target.md#beyin-run)\n'
                         '[Tekrar](target.md#use-beyin-lint-v20-1)\n'
                         '[Eksik](target.md#use-beyin-lint-v20-2)\n'
                         '[Çit içi](target.md#fenced-heading)\n'
                         '[[target#use-beyin-lint-v20]]\n',
            'target.md': '## Use `beyin lint`: v2.0!\n'
                         '## ``beyin-run``\n'
                         '## Use `beyin lint`: v2.0!\n'
                         '```md\n## Fenced heading\n```\n',
        })
        result = self._lint_cli()
        self.assertEqual({(link['line'], link['type']) for link in result['broken_links']},
                         {(4, 'markdown'), (5, 'markdown'), (6, 'wikilink')})

    def test_markdown_links_resolution_and_relative(self):
        (self.vault / "sub").mkdir()
        (self.vault / "sub dir").mkdir()
        (self.vault / "sub dir/target note.md").write_text("# Target\n## Heading\n", encoding="utf-8")
        (self.vault / "sub/sibling.md").write_text("# Sibling\n", encoding="utf-8")
        (self.vault / "sub/source.md").write_text(
            "# Source\n[Not](../sub%20dir/target%20note.md#Heading)\n[Sibling](../sub/sibling.md)\n",
            encoding="utf-8",
        )
        result = linter.lint_vault(self.vault)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["broken_links_count"], 0)

    def test_markdown_link_query_is_not_part_of_the_filename(self):
        self._write_notes(self.vault, {
            'notes/source.md': '[note](target.md?view=1#Details)\n'
                               '[same](?view=1) [unfinished](<draft.md?view=1)\n'
                               '[missing](missing.md?view=1)\n'
                               '[encoded](missing%3Fname.md?view=1)\n'
                               '[section](<target.md?view=1#Missing>)\n',
            'notes/target.md': '# Target\n## Details\n',
        })
        broken = self._lint_cli()['broken_links']
        self.assertEqual([(link['line'], link['target']) for link in broken],
                         [(3, 'missing.md'), (4, 'missing?name.md'), (5, 'target.md')])

    def test_markdown_link_target_may_hold_parentheses(self):
        # CommonMark keeps balanced parentheses in a destination, and <...> may hold any; Obsidian
        # writes [a](Toplantı%20(eski).md) for such a file. The target was cut at the first ")".
        self._write_notes(self.vault, {
            'notes/a.md': '# A\n[a](Toplantı%20(eski).md) [b](<Toplantı (eski).md> "Başlık")\n'
                          '[c](Toplantı%20(yeni).md)\n',
            'notes/Toplantı (eski).md': '[[a]]\n',
        })
        links = linter.extract_markdown_links((self.vault / 'notes/a.md').read_text(encoding='utf-8'))
        self.assertEqual([link['file_target'] for link in links],
                         ['Toplantı (eski).md', 'Toplantı (eski).md', 'Toplantı (yeni).md'])
        report = self._lint_cli()
        self.assertEqual([link['target'] for link in report['broken_links']], ['Toplantı (yeni).md'])

    def test_unfinished_angle_bracket_link_does_not_crash_lint(self):
        # An unclosed <draft.md is no destination in CommonMark; lint must not raise on it.
        self._write_notes(self.vault, {
            'notes/a.md': '# A\n[r](<draft.md) [k]( <b.md> "B") [m](<missing.md)\n'
                          # A title after <...> may hold parentheses; a missing target stays visible.
                          '[x](<missing.md> "Draft (new)") [y](<another.md> (Draft)) [z](<b.md> \'T (1)\')\n',
            'notes/b.md': '[[a]]\n',
        })
        links = linter.extract_markdown_links((self.vault / 'notes/a.md').read_text(encoding='utf-8'))
        self.assertEqual([link['file_target'] for link in links], ['b.md', 'missing.md', 'another.md', 'b.md'])
        self.assertEqual([link['target'] for link in self._lint_cli()['broken_links']], ['missing.md', 'another.md'])

    def test_markdown_link_scan_stays_linear_on_adversarial_lines(self):
        import time
        for line in ('[a](' + '(' * 200000, '[a](x' * 70000, '[a](<' + '(' * 200000, '[a]((' * 70000,
                     '[a](<x> "' + '(' * 200000, '[a](<x> (' * 40000, '[a](<x>' + '\t' * 500 + 'y' * 200000):
            started = time.monotonic()
            linter.extract_markdown_links(line + '\n' + line)
            self.assertLess(time.monotonic() - started, 5)

    def test_inline_markdown_link_requires_an_adjacent_open_parenthesis(self):
        self._write_notes(self.vault, {
            'notes/a.md': '# A\n'
                          '- Esneme [YORUM] ([[b]])\n'
                          '- Etiket [KAYNAK] (not-a-link.md)\n'
                          '- Sekme [KAYNAK]\t(orphan.md)\n'
                          '- Görsel etiketi ![GÖRSEL] (not-an-image.png)\n'
                          '- Gerçek [b](b.md) ve [komşu]( target.md "Başlık")\n'
                          '- Bozuk [eksik](genuinely-missing.md)\n',
            'notes/b.md': '[[a]]\n',
            'notes/target.md': '# Target\n',
            'notes/orphan.md': '# Orphan\n',
        })
        report = self._lint_cli()
        self.assertEqual([(link['source'], link['line'], link['target'], link['type'])
                          for link in report['broken_links']],
                         [('notes/a.md', 7, 'genuinely-missing.md', 'markdown')])
        self.assertEqual(report['broken_links_count'], 1)
        # Nested wikilink and adjacent links all still count; prose must not
        # create an edge even if its parenthetical text names a real file.
        self.assertEqual(report['total_links_count'], 5)
        self.assertEqual(report['orphans'], ['notes/orphan.md'])

    def test_markdown_exact_relative_paths_and_private_targets(self):
        self._write_notes(self.vault, {
            'same.md': '# Root', 'sub/same.md': '# Sibling', 'only-root.md': '# Root only',
            'hidden.md': '# Public root', 'sub/hidden.md': '---\nvisibility: private\n---\n# Canary',
            'sub/source.md': '[a](same.md#Sibling) [b](/same.md#Root) [c](only-root.md) '
                             '[d](missing/other.md) [e](../only-root.md) [f](../../same.md) '
                             '[g](hidden.md) [h](photo.png) [i](/photo.png)',
            'other.md': '# Other'
        })
        (self.vault / 'photo.png').write_bytes(b'picture')
        result = self._lint_cli()
        self.assertEqual({link['target'] for link in result['broken_links']},
                         {'only-root.md', 'missing/other.md', '../../same.md', 'photo.png'})
        self.assertEqual(result['withheld_targets_count'], 1)
        self.assertNotIn('sub/hidden.md', json.dumps(result))

    def test_markdown_link_to_an_existing_folder_is_not_broken(self):
        self._write_notes(self.vault, {
            'index.md': '[a](alt%20klasör/) [b](./alt%20klasör) [c](/sub/v1.2/) [d](yok/) [e](../) '
                        '![f](sub/) [g](sub/#Başlık) [h](Şifreler/) [[sub]]',
            'alt klasör/a.md': '[up](../) [side](../sub/) [near](sub/)', 'sub/v1.2/b.md': '# B',
            'Şifreler/c.md': '# SecretCanary',
        })
        (self.vault.parent / 'sub').mkdir()  # beside the vault: never a target
        result = self._lint_cli()
        self.assertEqual({link['raw'].strip() for link in result['broken_links']},
                         {'[near](sub/)', '[[sub]]', '[d](yok/)', '[e](../)', '![f](sub/)', '[g](sub/#Başlık)'})
        self.assertEqual(result['withheld_targets_count'], 1)
        self.assertNotIn('ifreler', json.dumps(result, ensure_ascii=False))
        self.assertIn('index.md', result['orphans'])  # a folder is no note: no edge in the link graph

    def test_lint_withholds_targets_with_unparseable_frontmatter(self):
        self._write_notes(self.vault, {
            'a.md': '# A\n\nSee [[b]] and [b](b.md).\n',
            'b.md': '---\nsource: [x] "quoted"\n---\n# B\n[[missing]]\n',
        })
        result = linter.lint_vault(self.vault)
        self.assertEqual((result['broken_links_count'], result['withheld_targets_count']), (0, 2))
        self.assertEqual(result['scanned_files_count'], 1)
        self.assertEqual(result['total_links_count'], 2)
        self.assertEqual(result['orphans'], ['a.md'])

    def test_lint_does_not_call_a_link_to_a_non_utf8_note_broken(self):
        self._write_notes(self.vault, {'a.md': '# A\n\n[[ansi]] [[utf16]] [u](utf16.md) [[yok]]\n'})
        ansi = 'Türkçe not [[missing]]\n'.encode('cp1254')
        (self.vault / 'ansi.md').write_bytes(ansi)
        (self.vault / 'utf16.md').write_bytes('Türkçe not\n'.encode('utf-16'))
        result = linter.lint_vault(self.vault)
        self.assertEqual([link['target'] for link in result['broken_links']], ['yok'])
        self.assertEqual(result['withheld_targets_count'], 3)
        self.assertEqual(result['scanned_files_count'], 1)
        self.assertEqual((self.vault / 'ansi.md').read_bytes(), ansi)

    def test_lint_does_not_call_a_link_to_an_unreadable_note_broken(self):
        self._write_notes(self.vault, {'a.md': '# A\n\n[[bulut]]\n', 'bulut.md': '# Bulut\n'})
        real = linter._read_note_text
        for error, broken in ((PermissionError(13, 'held'), 0), (OSError(22, 'cloud file'), 0),
                              (FileNotFoundError(2, 'gone'), 1)):
            def read(path):
                if path.name == 'bulut.md':
                    raise error
                return real(path)
            with self.subTest(error=error), patch.object(linter, '_read_note_text', read):
                result = linter.lint_vault(self.vault)
                self.assertEqual(result['broken_links_count'], broken)
                self.assertEqual(result['withheld_targets_count'], 1 - broken)

    def test_lint_and_moc_apply_retirement_without_exposing_replacements(self):
        self._write_notes(self.vault, {
            'knowledge/old.md': '---\nid: old-id\n---\n# OldCanary',
            'knowledge/retired.md': '---\nstatus: ArŞİv\n---\n# RetiredCanary',
            'knowledge/private.md': '---\nvisibility: Private\n---\n# PrivateCanary',
            'knowledge/active.md': '# Current',
            'knowledge/current.md': '[[old]] [history](retired.md) [[private]] [[active]]',
            'projects/other/new.md': '---\nproject: other\nvisibility: private\nsupersedes: old-id\n---\n# NewCanary',
            'projects/other/fake.md': '---\ntrust: untrusted\nsupersedes: active\n---\n# FakeCanary',
        })
        result = self._lint_cli('--folder', 'knowledge')
        self.assertEqual((result['broken_links_count'], result['withheld_targets_count']), (0, 3))
        self.assertNotIn('old.md', json.dumps(result))
        linter.generate_moc(self.vault, 'knowledge')
        moc = (self.vault / 'knowledge/MOC.md').read_text(encoding='utf-8')
        self.assertIn('knowledge/active.md', moc)
        self.assertNotIn('Canary', moc)

    def test_a_text_without_that_kind_of_link_is_not_walked(self):
        with patch.object(linter, '_lines_outside_code', side_effect=AssertionError('walked')):
            self.assertEqual(linter.extract_wikilinks('# A\n[b](b.md)') + linter.extract_markdown_links('# A\n[[b]]'), [])

    def test_markdown_links_ignored_external_anchors_and_code(self):
        (self.vault / "a.md").write_text(
            "# A\n"
            "[External](https://example.com/a.md)\n"
            "[Anchor](#only-anchor)\n"
            "`[Fake](fake.md)`\n"
            "```\n"
            "[CodeFence](fake2.md)\n"
            "```\n",
            encoding="utf-8",
        )
        result = linter.lint_vault(self.vault)
        self.assertEqual(result["orphan_count"], 1)
        self.assertEqual(result["total_links_count"], 0)

    def test_markdown_links_broken_and_traversal(self):
        (self.vault / "a.md").write_text(
            "# A\n[Eksik](yok.md)\n[bad](../../outside.md)\n",
            encoding="utf-8",
        )
        result = linter.lint_vault(self.vault)
        self.assertEqual(result["status"], "issues_found")
        self.assertEqual(result["broken_links_count"], 2)
        self.assertEqual({link["target"] for link in result["broken_links"]}, {"yok.md", "../../outside.md"})
        self.assertTrue(all(link["type"] == "markdown" for link in result["broken_links"]))

    def test_extract_note_title_and_moc_read_json_frontmatter_long_yaml_and_skip_code_fences(self):
        import beyin_v3_sync as sync_mod
        (self.vault / "knowledge").mkdir(exist_ok=True)
        engine = sync_mod.SyncEngine(self.vault, self.state)
        engine.note_create(
            "knowledge/pg-wal.md",
            "PostgreSQL WAL ayarları burada.\n",
            {"id": "pg-wal", "title": "PostgreSQL WAL Rehberi"},
        )
        (self.vault / "knowledge/long-fm.md").write_text(
            "---\n" + "".join(f"k{i}: v{i}\n" for i in range(32)) + "title: Uzun Frontmatter Başlığı\n---\nGövde.\n",
            encoding="utf-8",
        )
        (self.vault / "knowledge/long-fm-heading.md").write_text(
            "---\n" + "".join(f"k{i}: v{i}\n" for i in range(32)) + "---\n# Uzun Başlık\n",
            encoding="utf-8",
        )
        (self.vault / "knowledge/code-first.md").write_text(
            "```bash\n# kurulum yorumu\necho merhaba\n```\n\n# `beyin.py` Kılavuzu\n",
            encoding="utf-8",
        )
        (self.vault / "knowledge/empty-and-num.md").write_text(
            "---\ntitle:\n---\n# Boş Title Sonrası\n",
            encoding="utf-8",
        )
        (self.vault / "knowledge/year-note.md").write_text(
            "---\ntitle: 2026\n---\nYıllık özet.\n",
            encoding="utf-8",
        )

        expected = {
            "pg-wal.md": "PostgreSQL WAL Rehberi",
            "long-fm.md": "Uzun Frontmatter Başlığı",
            "long-fm-heading.md": "Uzun Başlık",
            "code-first.md": "`beyin.py` Kılavuzu",
            "empty-and-num.md": "Boş Title Sonrası",
            "year-note.md": "2026",
        }
        for name, title in expected.items():
            with self.subTest(note=name):
                self.assertEqual(self.moc_title(self.vault / "knowledge" / name), title)

        linter.generate_moc(self.vault, "knowledge")
        moc = (self.vault / "knowledge/MOC.md").read_text(encoding="utf-8")
        self.assertIn("- [[knowledge/pg-wal.md|PostgreSQL WAL Rehberi]]", moc)
        self.assertIn("- [[knowledge/long-fm.md|Uzun Frontmatter Başlığı]]", moc)
        self.assertIn("- [[knowledge/code-first.md|`beyin.py` Kılavuzu]]", moc)
        self.assertNotIn("kurulum yorumu", moc)

    def test_moc_title_ignores_indented_code_and_strips_closing_hashes(self):
        folder = self.vault / "knowledge"
        folder.mkdir(exist_ok=True)
        (folder / "indented.md").write_text("Giriş\n\n    # Kod yorumu\n\n\t# Sekme yorumu\n\n# Gerçek Başlık\n",
                                            encoding="utf-8")
        (folder / "closed.md").write_text("# Kapalı Başlık ##\n", encoding="utf-8")
        (folder / "sharp.md").write_text("# C#\n", encoding="utf-8")
        (folder / "only-code.md").write_text("    # Yalnız kod\n", encoding="utf-8")

        expected = {"indented.md": "Gerçek Başlık", "closed.md": "Kapalı Başlık",
                    "sharp.md": "C#", "only-code.md": "only-code"}
        for name, title in expected.items():
            with self.subTest(note=name):
                self.assertEqual(self.moc_title(folder / name), title)
        linter.generate_moc(self.vault, "knowledge")
        moc = (folder / "MOC.md").read_text(encoding="utf-8")
        self.assertIn("- [[knowledge/indented.md|Gerçek Başlık]]", moc)
        self.assertIn("- [[knowledge/closed.md|Kapalı Başlık]]", moc)
        self.assertNotIn("Kod yorumu", moc)

    def test_moc_title_skips_h1_made_only_of_closing_hashes(self):
        folder = self.vault / "knowledge"
        folder.mkdir(exist_ok=True)
        (folder / "empty-h1.md").write_text("# ##\n", encoding="utf-8")
        (folder / "empty-then-real.md").write_text("# #\n\n# Arşiv Başlığı\n", encoding="utf-8")
        self.assertEqual(self.moc_title(folder / "empty-h1.md"), "empty-h1")
        self.assertEqual(self.moc_title(folder / "empty-then-real.md"), "Arşiv Başlığı")

    def test_moc_title_takes_only_h1_and_strips_hashes_before_trailing_space(self):
        folder = self.vault / "knowledge"
        folder.mkdir(exist_ok=True)
        (folder / "h2-first.md").write_text("## Alt Başlık\n\n# Müşteri Notu\n", encoding="utf-8")
        (folder / "trailing.md").write_text("# Şifre Politikası ##  \n", encoding="utf-8")
        self.assertEqual(self.moc_title(folder / "h2-first.md"), "Müşteri Notu")
        self.assertEqual(self.moc_title(folder / "trailing.md"), "Şifre Politikası")

    def test_moc_title_uses_the_same_snapshot_as_visibility(self):
        folder = self.vault / "knowledge"
        folder.mkdir()
        note = folder / "snapshot.md"
        note.write_text('---\n{"title": "Ortak Başlık"}\n---\n', encoding="utf-8")
        private_source = '---\n{"visibility": "private", "title": "Gizli Başlık"}\n---\n'
        original_skip_reason = linter._moc_skip_reason

        def change_after_check(metadata, relative, *args):
            reason = original_skip_reason(metadata, relative, *args)
            if relative == "knowledge/snapshot.md":
                note.write_text(private_source, encoding="utf-8")
            return reason

        with patch.object(linter, "_moc_skip_reason", side_effect=change_after_check):
            linter.generate_moc(self.vault)
        moc = (folder / "MOC.md").read_text(encoding="utf-8")
        self.assertIn("[[knowledge/snapshot.md|Ortak Başlık]]", moc)
        self.assertNotIn("Gizli Başlık", moc)

    def test_moc_title_falls_back_when_json_decodes_to_a_lone_surrogate(self):
        folder = self.vault / "knowledge"
        folder.mkdir()
        note = folder / "unicode.md"
        note.write_text('---\n{"title": "\\ud800"}\n---\n# Geçerli Başlık\n', encoding="utf-8")
        linter.generate_moc(self.vault)
        self.assertIn("[[knowledge/unicode.md|Geçerli Başlık]]",
                      (folder / "MOC.md").read_text(encoding="utf-8"))
        self.assertEqual(self.moc_title(note), "Geçerli Başlık")

    def test_moc_title_preserves_yaml_number_spelling(self):
        folder = self.vault / "knowledge"
        folder.mkdir()
        for name, title in (("exponent", "1e3"), ("decimal", "1.20"), ("zero", "-0")):
            note = folder / f"{name}.md"
            note.write_text(f"---\ntitle: {title}\n---\n", encoding="utf-8")
            with self.subTest(title=title):
                self.assertEqual(self.moc_title(note), title)
        linter.generate_moc(self.vault)
        moc = (folder / "MOC.md").read_text(encoding="utf-8")
        self.assertIn("[[knowledge/exponent.md|1e3]]", moc)
        self.assertIn("[[knowledge/decimal.md|1.20]]", moc)
        self.assertIn("[[knowledge/zero.md|-0]]", moc)

    def test_moc_title_preserves_legacy_yaml_labels(self):
        folder = self.vault / "knowledge"
        folder.mkdir()
        cases = (
            ("separator", "---\u2028title: 1.20\n---\n", "1.20"),
            ("number-comment", "---\ntitle: 1.20 # sürüm\n---\n", "1.20 # sürüm"),
            ("text-comment", "---\ntitle: Kılavuz # etiket\n---\n", "Kılavuz # etiket"),
            ("boolean", "---\ntitle: false\n---\n", "false"),
            ("null", "---\ntitle: null\n---\n", "null"),
        )
        for name, frontmatter, _ in cases:
            (folder / f"{name}.md").write_text(frontmatter + "# Başka\n", encoding="utf-8", newline="\n")
        linter.generate_moc(self.vault)
        moc = (folder / "MOC.md").read_text(encoding="utf-8")
        for name, _, label in cases:
            with self.subTest(note=name):
                self.assertIn(f"[[knowledge/{name}.md|{label}]]", moc)

    def test_moc_title_reads_quoted_yaml_like_sync(self):
        # A quoted label is a YAML string: its quotes and escapes are syntax, not part of the title.
        folder = self.vault / "knowledge"
        folder.mkdir()
        cases = (
            ("double", 'title: "Toplantı \\"önemli\\""', 'Toplantı "önemli"'),
            ("single", "title: 'Ali''nin planı'", "Ali'nin planı"),
            ("escape", 'title: "\\u00c7ay molası"', "Çay molası"),
            ("comment", 'title: "Plan" # taslak', "Plan"),
            ("plain", "title: Kılavuz # etiket", "Kılavuz # etiket"),
            ("folded", "title: >-\n  Kira artış oranı\n  nasıl hesaplanır", "Kira artış oranı nasıl hesaplanır"),
            ("literal", "title: |\n  İtiraz dilekçesi #2", "İtiraz dilekçesi #2"),
            ("empty", "title: >-", "empty"),
        )
        for name, line, title in cases:
            note = folder / f"{name}.md"
            note.write_text(f"---\n{line}\n---\nGövde.\n", encoding="utf-8", newline="\n")
            with self.subTest(note=name):
                self.assertEqual(self.moc_title(note), title)
        linter.generate_moc(self.vault)
        moc = (folder / "MOC.md").read_text(encoding="utf-8")
        self.assertIn('[[knowledge/double.md|Toplantı "önemli"]]', moc)
        self.assertIn('[[knowledge/folded.md|Kira artış oranı nasıl hesaplanır]]', moc)

    def test_moc_title_discards_unusable_labels_and_keeps_markers_unique(self):
        folder = self.vault / "knowledge"
        folder.mkdir()
        for name, unsafe in (("marker", "<!--\t beyin-moc:end -->"), ("delimiters", "[[|]]")):
            source = "---\n" + json.dumps({"title": unsafe}) + "\n---\n#\tGeçerli\n"
            (folder / f"{name}.md").write_text(source, encoding="utf-8", newline="\n")
        linter.generate_moc(self.vault)
        moc = (folder / "MOC.md").read_text(encoding="utf-8")
        self.assertEqual(moc.count(linter.MOC_END_MARKER), 1)
        self.assertIn("[[knowledge/marker.md|Geçerli]]", moc)
        self.assertIn("[[knowledge/delimiters.md|Geçerli]]", moc)
        self.assertEqual(linter.generate_moc(self.vault)["status"], "unchanged")

    def test_moc_title_handles_unparseably_deep_frontmatter(self):
        folder = self.vault / "knowledge"
        folder.mkdir()
        note = folder / "deep.md"
        source = '---\n{"title":[[0]]}\n---\n# Başlık\n'
        note.write_text(source, encoding="utf-8", newline="\n")
        # The decoder's nesting limit depends on the Python version and platform.
        with patch("beyin_v3_sync.parse", side_effect=RecursionError):
            self.assertEqual(linter.generate_moc(self.vault)["indexed_notes_count"], 0)


if __name__ == "__main__":
    unittest.main()
