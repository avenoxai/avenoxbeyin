"""#368. `lint`: which links count, where they lead, and what the report says. The MOC is in v3_lint_moc_headings_test.py."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
import tracemalloc
import unicodedata
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_entry
import beyin_v3
import beyin_v3_hook as hook
import beyin_v3_hygiene as hygiene
import beyin_v3_triage as triage
from beyin_v3_projections import check_instruction_conflicts, knowledge_freshness
from beyin_v3_sync import SyncEngine
import graf_kontrol
import beyin_v3_references as references
import beyin_v3_audit as audit
import beyin_v3_lint as linter
from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import ScratchDirectory, isolated_env, snapshot

CLI_SPEC = importlib.util.spec_from_file_location('beyin_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(CLI_SPEC)
CLI_SPEC.loader.exec_module(cli)
LIMIT = linter.LINT_REPORT_LIMIT
FULL = 'b' * 64  # the name of a receipt is a sha256


def nfd(text):
    return unicodedata.normalize('NFD', text)


class LintVault(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def write(self, notes, vault=None, newline=None):
        for source, content in notes.items():
            path = (vault or self.vault) / source
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding='utf-8', newline=newline)

    def lint(self, notes, folder=None):
        self.write(notes)
        return linter.lint_vault(self.vault, folder)

    def broken(self, notes):
        return [link['raw'].strip() for link in self.lint(notes)['broken_links']]

    def lint_cli(self, *args):
        report, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'lint', *args],
                                return_result=True)
        self.assertEqual(code, 0, report)
        return report


class MarkdownOpenerTest(LintVault):
    def test_escaped_brackets_are_literal_and_escaped_bang_leaves_a_link(self):
        text = r'\[example](one.md) \\[real](two.md) \![plain](three.png) ![image](four.png)'
        self.assertEqual([(item['raw'], item['is_embed']) for item in linter.extract_markdown_links(text)],
                         [('[real](two.md)', False), ('[plain](three.png)', False), ('![image](four.png)', True)])
        report = self.lint({'note.md': r'\[sample](demo.md) \\\[literal](gone.md) [real](missing.md)'})
        self.assertEqual([row['target'] for row in report['broken_links']], ['missing.md'])

    def test_spaces_before_bracket_are_not_part_of_an_image_or_link(self):
        text = ' ! [link](one.png)   ![image](two.png)    [last](three.md)'
        self.assertEqual([(item['raw'], item['is_embed']) for item in linter.extract_markdown_links(text)],
                         [('[link](one.png)', False), ('![image](two.png)', True), ('[last](three.md)', False)])

    def test_long_indentation_does_not_truncate_the_reported_link(self):
        result = self.lint({'sample.md': ' ' * 4000 + '[label](absent.md)\n'})
        self.assertEqual(result['broken_links'][0]['raw'], '[label](absent.md)')


class HeadingLinkTest(LintVault):
    # what is tried, b.md, links that open, links that do not
    CASES = (
        ('up to three spaces before the heading', ' ## One\n\n   ## Two Words\n\n    ## Code\n   ##Broken\n',
         ('[[b#One]]', '[Two](b.md#two-words)'), ('[[b#Code]]', '[[b#Broken]]')),
        ('inline code is no indentation', '`C`# Dili\n\n`a`## Notlar\n\n  ## Use `x` now\n## Var Olan\n',
         ('[[b#Use `x` now]]', '[[b#Var Olan]]'), ('[[b#Dili]]', '[[b#Notlar]]')),
        ('a heading is one line', '#\nMissing\n## Var Olan\n', ('[[b#Var Olan]]',), ('[[b#Missing]]',)),
        ('Obsidian leaves out : | and brackets', '## Karar: fiyat sabit\n## 2026-12-25 · 14:30\n'
         '## [[c]] görüşmesi\n## Plan A | B\n## Notlar\n',
         ('[[b#Karar fiyat sabit]]', '[[b#Karar: fiyat sabit]]', '[[b#2026-12-25 · 14 30]]', '[[b#c görüşmesi]]',
          '[[b#Plan A B]]', '[Karar](b.md#Karar%20fiyat%20sabit)', '[[c]]'),
         ('[[b#Karar fiyat]]', '[[b#Kararfiyat sabit]]', '[[b#^Notlar]]')),
        ('a link that leaves the code out does not open', '## Komut: `lint` çalıştır\n## Adım `a:b` sonra\n',
         ('[[b#Komut `lint` çalıştır]]', '[[b#Komut: `lint` çalıştır]]', '[[b#Adım `a b` sonra]]'),
         ('[[b#Komut çalıştır]]', '[[b#Adım sonra]]', '[[b#`a`, `b`#`c`]]')),
        ('signs, code, bold and a path of headings', '# Toplantı: bütçe\n## C# ve F#\n## C#\n## `config` dosyası ##\n'
         '## **Önemli** <!-- kart -->\n## C:\\Temp notları\n# Kararlar\n## Kira\n### Ocak\n# Sonra\n## ???\n',
         [nfd(link) for link in (
             '[[b#Toplantı bütçe]]', '[[b#Toplantı: bütçe]]', '[[b#C ve F]]', '[[b#C# ve F#]]', '[[b#C#]]',
             '[[b#config dosyası]]', '[[b#`config` dosyası]]', '[[b#Önemli]]', '[[b#**önemli**]]', '[[b#???]]',
             '[[b#C Temp notları]]', '[[b#Kararlar#Kira]]', '[[b#Kararlar#Ocak]]', '[[b#Kararlar#Kira#Ocak\\|x]]',
             '[t](b.md#Toplantı%20bütçe)')],
         ('[[b#Toplantı]]', '[[b#toplantı-bütçe]]', '[[b#Sonra#Kira]]', '[[b#Kira#Kararlar]]', '[[b#Kararlar#Yok]]',
          '[[b#!!]]')),
        ('block ids', 'Sonuç burada. ^olcum-1\n\n- madde\n\n^Liste\n\n2^10 ve a^b\n\n`kod ^satirici`\n\n'
         '```\nörnek ^kod\n```\n',
         ('[[b#^olcum-1]]', '![[b#^liste]]', '[Ölçüm](b.md#^olcum-1)'),
         ('[[b#^yok]]', '[[b#^10]]', '[[b#^b]]', '[[b#^kod]]', '[[b#^satirici]]', '[Yok](b.md#^yok)')),
        ('nothing inside a comment', '# B\n\n%%\n## Eski\n%%\n\nmetin <!-- ^gizli\n-->\n',
         ('[[b]]',), ('[[b#Eski]]', '[[b#^gizli]]')),
        ('nothing inside code', '# Kurulum\n```bash\n# Install\nif [[ -f x ]]; then echo; fi\n```\n',
         ('[[b#Kurulum]]',), ('[[b#Install]]',)),
        ('a composed link and a decomposed heading', nfd('# Not\n\n## İlk Çıktı Özeti\n'),
         ('[git](b.md#ilk-çıktı-özeti)',), ()),
        ('a decomposed link and a composed heading', '# Not\n\n## Şablon Değerleri\n',
         (nfd('[git](b.md#şablon-değerleri)'),), ()),
        ('suffix collisions', '# A\n# A\n# A-1\n# A\n# !!!\n',
         ('[a](b.md#a)', '[b](b.md#a-1)', '[c](b.md#a-1-1)', '[d](b.md#a-2)'), ('[e](b.md#a-3)',)),
        ('a slug alone', '# Deployment Guide\n', ('[guide](b.md#deployment-guide)',), ()),
        ('a slug is for a Markdown link only', '# Deployment Guide\n## Deployment Guide\n## Release Notes: v2.0!\n',
         ('[guide](b.md#deployment-guide)', '[literal](b.md#Deployment%20Guide)', '[two](b.md#deployment-guide-1)',
          '[punctuation](b.md#release-notes-v20)', '[[b#Deployment Guide]]'),
         ('[[b#deployment-guide]]', '[missing](b.md#deployment-guide-2)')),
        ('a slug keeps inline code, not a fence', '## Use `beyin lint`: v2.0!\n## ``beyin-run``\n'
         '## Use `beyin lint`: v2.0!\n```md\n## Fenced heading\n```\n',
         ('[Kılavuz](b.md#use-beyin-lint-v20)', '[Komut](b.md#beyin-run)', '[Tekrar](b.md#use-beyin-lint-v20-1)'),
         ('[Eksik](b.md#use-beyin-lint-v20-2)', '[Çit içi](b.md#fenced-heading)', '[[b#use-beyin-lint-v20]]')),
        ('Turkish letters in a slug', '## Şifre Yönetimi\n## İlk Kurulum\n## İlk Kurulum\n## IŞIK\n## Çıktı & Sonuç\n'
         '## Straße Guide\n## Strasse Guide\n',
         ('[Şifre](b.md#şifre-yönetimi)', '[İlk](b.md#i%CC%87lk-kurulum)', '[Alt](b.md#ilk-kurulum)',
          '[Tekrar](b.md#i%CC%87lk-kurulum-1)', '[Alt tekrar](b.md#ilk-kurulum-1)', '[IŞIK](b.md#işik)',
          '[Çıktı](b.md#çıktı--sonuç)', '[Straße](b.md#stra%C3%9Fe-guide)', '[Strasse](b.md#strasse-guide)',
          '[[b#İlk Kurulum]]'),
         ('[Yanlış tekrar](b.md#strasse-guide-1)', '[Noktasız](b.md#ışık)', '[[b#ilk-kurulum]]')),
    )

    def test_only_links_that_open_in_obsidian_count(self):
        self.write({'c.md': '# C\n'})
        for reason, note, opens, dead in self.CASES:
            with self.subTest(reason):
                links = (*opens, *dead)
                report = self.lint({'b.md': note, 'a.md': '\n'.join(links)})
                self.assertNotIn('b.md', report['orphans'])
                self.assertEqual(sorted(link['line'] for link in report['broken_links']),
                                 list(range(len(opens) + 1, len(links) + 1)))

    def test_code_in_a_heading_is_part_of_the_link_destination(self):
        note = '## `init`: kurulum\n## Komut `lint` örneği\n## `status`\n'
        opens = ['[[b#`init` kurulum]]', '[[b#Komut `lint` örneği]]', '[[b#`status`]]']
        broken = ['[[b#`missing`]]', '[[b#Komut `sync` örneği]]', '[[b#kurulum]]']
        report = self.lint({'a.md': '\n'.join(opens + broken), 'b.md': note})
        self.assertEqual([row['line'] for row in report['broken_links']], [4, 5, 6])
        self.assertEqual([row['raw'] for row in report['broken_links']], broken)

    def test_markdown_destinations_keep_code_in_heading_fragments(self):
        note = '## Use `x` now\n## `run`\n'
        links = ['[guide](<b.md#Use `x` now>)', '[run](b.md#`run` "command")',
                 '[other](<b.md#Use `y` now>)', '[absent](b.md#`absent`)']
        report = self.lint({'a.md': '\n'.join(links + ['`[skip](missing.md)`']), 'b.md': note})
        self.assertEqual([r['line'] for r in report['broken_links']], [3, 4])
        self.assertEqual([r['raw'] for r in report['broken_links']], links[2:])

    def test_table_row_escaped_alias_pipe_is_not_part_of_the_target(self):
        # Obsidian writes [[note#heading\|alias]] inside a table so the pipe does not split the cell.
        table = ('| a | b |\n|---|---|\n| [[b\\|kisa]] | [[b#Var Olan\\|bölüm]] |\n'
                 '| [[b#Missing\\|yok]] | x |\n| [[b#Var Olan\\\\\\|üç]] | x |\n')
        self.assertEqual([(link['file_target'], link['heading'], link['display'])
                          for link in linter.extract_wikilinks(table)[:3]],
                         [('b', None, 'kisa'), ('b', 'Var Olan', 'bölüm'), ('b', 'Missing', 'yok')])
        # Only the one escape character goes: three backslashes do not reach the bare heading.
        self.assertEqual(self.broken({'b.md': '## Var Olan\n', 'a.md': table}),
                         ['[[b#Missing\\|yok]]', '[[b#Var Olan\\\\\\|üç]]'])

    def test_each_target_is_parsed_once_per_run(self):
        self.write({'big.md': '# Giris\n## Kurulum Kılavuzu\n' + 'metin satiri\n' * 200, 'small.md': '# Tek\n',
                    'a.md': '[[big#Giris]] ' * 300 + '[[big#Yok]] ' * 3 + '[k](big.md#kurulum-kılavuzu) ' * 300
                    + '[y](big.md#yok-boyle) ' * 2 + '[[small#Tek]] ' * 50 + '[[small#Eksik]]\n'})
        with patch.object(linter, '_headings', wraps=linter._headings) as headings, \
                patch.object(linter, '_heading_anchors', wraps=linter._heading_anchors) as anchors:
            broken = linter.manage(self.vault, 'lint')['broken_links']
        self.assertEqual((headings.call_count, anchors.call_count), (2, 1))
        self.assertEqual(sorted(link['target'] for link in broken), ['big'] * 3 + ['big.md'] * 2 + ['small'])

    def test_lost_heading_target_is_read_only_once(self):
        # A self-link guarantees that the body was scanned before its target disappears.
        self.write({'a.md': '# Giris\n' + '[[a#Giris]] ' * 20})
        with patch.object(Path, 'read_text', side_effect=[(self.vault / 'a.md').read_text(encoding='utf-8'),
                                                         OSError('gone')]) as read:
            report = linter.lint_vault(self.vault)
        self.assertEqual((report['broken_links_count'], read.call_count), (20, 2))


class LinkTextTest(LintVault):
    def test_a_text_without_that_kind_of_link_is_not_walked(self):
        with patch.object(linter, '_lines_outside_code', side_effect=AssertionError('walked')):
            self.assertEqual(linter.extract_wikilinks('# A\n[b](b.md)') + linter.extract_markdown_links('# A\n[[b]]'), [])

    def test_extract_wikilinks(self):
        text = ('\n# System Overview\nThis note links to [[Architecture]] and [[Architecture|System Architecture]].\n'
                '[[Architecture#Database]] and [[Architecture#Database|DB Schema]].\n[[#Summary]]\n![[diagram.png]]\n'
                '[[Components/Auth]]\n')
        self.assertEqual([(link['file_target'], link['heading'], link['display'], link['is_embed'], link['line'])
                          for link in linter.extract_wikilinks(text)],
                         [('Architecture', None, None, False, 3),
                          ('Architecture', None, 'System Architecture', False, 3),
                          ('Architecture', 'Database', None, False, 4),
                          ('Architecture', 'Database', 'DB Schema', False, 4),
                          ('', 'Summary', None, False, 5), ('diagram.png', None, None, True, 6),
                          ('Components/Auth', None, None, False, 7)])

    def test_links_inside_obsidian_comments_are_not_links(self):
        result = self.lint({
            'seen.md': '# Seen', 'hidden.md': '# Hidden',
            'a.md': '%% [[gone]] [g](gone.md) [[hidden]] %% [[seen]]\n%%\n[[gone-too]]\n%% [[after]]\n'
                    '`%%` [[coded]] `%%`\n```\n%%\n```\n[[fenced-after]]\n50 %% [[unpaired]]\n'})
        self.assertEqual([(link['target'], link['line']) for link in result['broken_links']],
                         [('after', 4), ('coded', 5), ('fenced-after', 9), ('unpaired', 10)])
        self.assertIn('hidden.md', result['orphans'])
        self.assertNotIn('seen.md', result['orphans'])

    def test_two_stray_percent_signs_hide_no_link_between_them(self):
        self.assertEqual(self.broken({'a.md': 'Kur 50%% [[x]]\n[[gone]]\nFaiz 20%% [[y]]\n%% [[hidden]] %%\n[[z]]\n'}),
                         ['[[x]]', '[[gone]]', '[[y]]', '[[z]]'])

    def test_a_code_span_quotes_a_link(self):
        for text, wiki, markdown in (
                ('Write ``[[missing]]`` or ``[a](gone.md)`` like this.', [], []),
                ('Span ``with ` inside [[also-code]]`` and `[[single-code]]`.', [], []),
                ('Real [[real]] after an unclosed ` here.', ['real'], []),
                ('Mismatched `` [[real2]] ` runs stay text.', ['real2'], []),
                ('Kod `[[ -n "$x" ]]`\n~~~\n[[yok]]\n~~~\n```\n[CodeFence](fake2.md)\n```\n', [], []),
                (r'Escaped \`` [real](real.md) `` end.', [], ['real.md']),
                (r'Code `` [inside](inside.md) \`` [real](real.md)', [], ['real.md']),
                (r'Escaped \` [real](real.md) ` end.', [], ['real.md']),
                (r'Even \\`` [inside](inside.md) `` end.', [], []),
                (r'Odd \`` [inside](inside.md) ` end.', [], []),
                (r'Plain ` [inside](inside.md) \` [real](real.md)', [], ['real.md'])):
            with self.subTest(text):
                self.assertEqual([link['file_target'] for link in linter.extract_wikilinks(text)], wiki)
                self.assertEqual([link['file_target'] for link in linter.extract_markdown_links(text)], markdown)

    def test_code_around_a_wikilink_and_inside_its_heading_have_different_roles(self):
        text = ('`[[example]]` <!-- [[comment]] -->\n'
                '![[manual#Use `a|b`|syntax]] then ``[[sample#`show`]]`` and [[manual#`run`]]')
        links = linter.extract_wikilinks(text)
        self.assertEqual([(r['file_target'], r['heading'], r['display'], r['is_embed'], r['line']) for r in links],
                         [('manual', 'Use `a|b`', 'syntax', True, 2), ('manual', '`run`', None, False, 2)])
        self.assertEqual(self.broken({'a.md': text, 'manual.md': '## Use `a|b`\n## `run`\n'}), [])

    def test_links_in_comments_and_nested_code_are_ignored(self):
        self.write({'b.md': '# B\n'})
        for text in ('%%\n[[yok]]\n\n[x](yok.md)\n%%', 'metin <!-- [[yok]] --> son',
                     '- a\n    - b\n\n        ```md\n        [[yok]]\n        ```',
                     '- ```md\n  [[yok]]\n  ```', '> [!tip] Örnek\n> ```md\n> [[yok]]\n> ```',
                     '1. a\n  1. b\n    1. c\n       ```md\n       [[yok]]\n       ```',
                     '- a\n    - b\nsürüyor\n      ```md\n      [[yok]]\n      ```'):
            for newline in ('\n', '\r\n'):
                with self.subTest(text=text, newline=newline):
                    note = f'{text}\n\n[[b]] [[kayıp]]\n'.replace('\n', newline).encode()
                    self.assertEqual(self.broken({'a.md': note}), ['[[kayıp]]'])

    def test_links_below_code_and_in_indented_list_text_are_read(self):
        for text in ('- ```sh\n  x\n  ```\n- [[kayıp]]', '- a\n\n  [[kayıp]]', '- a\n\n    - [[kayıp]]',
                     'metin\n    [[kayıp]]', '1. a\n  1. b\n    1. [[kayıp]]', '`%%` [[kayıp]] `%%`',
                     '%% yarım\n\n[[kayıp]]', '## Kişiler\n\t- [[kayıp]]', '## Kişiler\n\n    * [[kayıp]]',
                     '1. Kur:\n    ```bash\npip install x\n```\n\n[[kayıp]]',
                     '- ```bash\n  pip\n\n[[kayıp]]\n\n```\nx\n```',
                     '%% not: güncelle\n[[kayıp]]\n```mermaid\n%% düğüm\n```', '> ```\n> x\n\n[[kayıp]]'):
            with self.subTest(text=text):
                self.assertEqual([link['raw'] for link in linter.extract_wikilinks(text)], ['[[kayıp]]'])

    def test_pasted_separators_do_not_shift_the_line_number(self):
        broken = self.lint({'a.md': 'Slayttan\x0byapıştırılan\u2028metin\x0c\n[[yok]]\n'})['broken_links']
        self.assertEqual([link['line'] for link in broken], [2])

    def test_bracket_runs_do_not_hide_links_or_stall_readers(self):
        # A pasted array used to make every [ scan the entire remainder of the line.
        started = time.monotonic()
        pasted = '\n'.join(('[' * 150000, '[a' * 75000, '[[' * 75000 + 'x', '[' * 150000 + '](',
                            '[[\n' * 50000, '[a](<' * 30000))
        self.write({'knowledge/Paste.md': pasted + '\n[[Var]] [[Yok Not]]\n',
                    'knowledge/Var.md': '# Var\n\n[[Paste]] [b](Paste.md)\n'})
        audit.audit_memory(self.vault, self.state)
        _, broken, _ = graf_kontrol.tara(self.vault)
        self.assertEqual([target for _, target in broken], ['Yok Not'])
        self.write({'AGENTS.md': pasted + '\n[[Yok Not]] [r](docs/yok.md) [[Var]]\n'})
        report = references.check(self.vault)
        self.assertEqual(sorted(row['target'] for row in report['dead']), ['Yok Not', 'docs/yok.md'])

        rejected = {'id': 'eski', 'source': 'profil/eski.md', 'kind': 'inference', 'validity': 'rejected',
                    'text': 'Synthetic claim.'}
        records = [rejected,
                   {'id': 'yapistirilan', 'source': 'notlar/yapistirilan.md', 'text': pasted},
                   {'id': 'plan', 'source': 'notlar/plan.md', 'text': 'Rests on [a](../profil/eski.md).'}]
        dependents, ambiguous = beyin_v3.rejected_dependents(records)
        self.assertEqual([(row['source'], row['link']) for row in dependents],
                         [('notlar/plan.md', '[a](../profil/eski.md)')])
        self.assertEqual(ambiguous, [])
        self.assertLess(time.monotonic() - started, 10)

    def test_ordinary_links_read_the_same(self):
        body = ('[a](b(c).md) [x](<y z.md> "t") [[w]] [p [q](r.md) [d](https://ornek.test/e.md) '
                '[f](g.md#bolum) \\[h](i.md) ![resim](j.png) [k](<../l.md>) a[[m](n.md)')
        self.assertEqual(audit._link_keys_from_body(body, 'knowledge/ornek.md'),
                         ((True, 'w'), (False, 'knowledge/b(c)'), (False, 'knowledge/y z'),
                          (False, 'knowledge/r'), (False, 'knowledge/g'), (False, 'l'), (False, 'knowledge/n')))
        keys = beyin_v3._link_keys({'text': '[p [q](r.md) ve [[eski|takma]]', 'source': 'notlar/a.md'})
        self.assertEqual(keys, [('[[eski|takma]]', 'eski'), ('[q](r.md)', 'notlar/r.md')])
        self.assertEqual([m.group(1) for m in references.WIKI.finditer('[[a]] [[[b]]] ![[c|d]] [[e\\|f]]')],
                         ['a', 'b', 'c|d', 'e\\|f'])
        self.assertEqual([m.group(1) for m in references.LINK.finditer('[a](b(c).md) [p [q](<r s.md>) ![i](j.png) [t](<u<v.md>)')],
                         ['b(c).md', '<r s.md>', 'j.png', '<u<v.md>'])

    def test_link_scans_stay_linear_on_adversarial_lines(self):
        for scan, lines in (
                (linter.extract_wikilinks, ('[[' + 'a' * 200000, '[[a' * 70000, '[[' + 'a|' * 100000, '![[' * 70000,
                                            '`' * 200000, '` ' * 100000, '`` `' * 50000,
                                            ''.join('`' * n + 'x' for n in range(1, 600)))),
                (linter.extract_markdown_links, ('[a](' + '(' * 200000, '[a](x' * 70000, '[a](<' + '(' * 200000,
                                                 '[a]((' * 70000, '[a](<x> "' + '(' * 200000, '[a](<x> (' * 40000,
                                                 '[a](<x>' + '\t' * 500 + 'y' * 200000))):
            for line in lines:
                with self.subTest(line[:8]):
                    started = time.monotonic()
                    scan(line + '\n' + line)
                    self.assertLess(time.monotonic() - started, 5)


class ResolveTest(LintVault):
    def test_root_relative_and_partial_path_links(self):
        result = self.lint({
            'note.md': '# N', 'a.md': '[[./note]]', 'knowledge/kavramlar/temel.md': '# T',
            'p/x.md': '[[kavramlar/temel]] [[knowledge/kavramlar/temel.md]] [[knowledge/kavramlar/temel]]',
            'b/note.md': '# B', 'b/sub/source.md': '[[../note]] [[./note]] [[missing/temel]]',
            'p/main.md': '[[temel]] [[x]]'})
        self.assertEqual(sorted((link['source'], link['raw']) for link in result['broken_links']),
                         [('b/sub/source.md', '[[./note]]'), ('b/sub/source.md', '[[missing/temel]]')])
        for name in ('a.md', 'b/note.md', 'knowledge/kavramlar/temel.md', 'p/x.md'):
            self.assertNotIn(name, result['orphans'])

    def test_ambiguous_wikilinks_warn_without_changing_the_selected_edge(self):
        private = '---\nvisibility: private\n---\n'
        report = self.lint({'a/plans/Plan.md': '# Plan', 'b/plans/Plan.md': '# Plan', 'c/plans/Plan.md': private,
                            'start.md': '[[Plan|next]]\n[[plans/Plan]]'})
        self.assertEqual(report['ambiguous_links_count'], 2)
        self.assertEqual(report['ambiguous_links'], [
            {'source': 'start.md', 'line': 1, 'target': 'Plan', 'candidate_count': 2},
            {'source': 'start.md', 'line': 2, 'target': 'plans/Plan', 'candidate_count': 2}])
        self.assertEqual((report['status'], report['broken_links_count']), ('ok', 0))
        chosen = {linter.resolve_wikilink(self.vault, target, 'start.md')['resolved_path']
                  for target in ('Plan', 'plans/Plan')}
        self.assertEqual(set(report['orphans']), {'a/plans/Plan.md', 'b/plans/Plan.md'} - chosen)
        self.assertEqual(report['unlinked'], ['start.md'])

    def test_an_exact_path_or_one_visible_note_is_not_ambiguous(self):
        report = self.lint({'a/Guide.md': '# Guide', 'b/Guide.md': '# Guide', 'a/Only.md': '# Guide',
                            'b/Only.md': '---\nvisibility: private\n---\n',
                            'a/start.md': '[[Guide]] [[b/Guide]] [[../b/Guide]] [[Only]]'})
        self.assertEqual((report['ambiguous_links_count'], report['broken_links_count']), (0, 0))

    def test_ambiguous_wikilinks_are_scoped_and_bounded(self):
        notes = dict.fromkeys(('a/Card.md', 'b/Card.md', 'outside.md', 'notes/start.md'), '[[Card]]\n' * (LIMIT + 1))
        report = self.lint(notes, 'notes')
        self.assertEqual((report['ambiguous_links_count'], len(report['ambiguous_links'])), (LIMIT + 1, LIMIT))
        self.assertEqual(report['truncated']['ambiguous_links'], 1)
        self.assertEqual(report['folder_counts'][0]['ambiguous_links'], LIMIT + 1)

    def test_attachments_resolve_by_name_and_dotted_note_names_stay_notes(self):
        self.write(dict.fromkeys(('ekler/diyagram.png', 'dosyalar/belge.pdf', 'gizli/diagram.png'), b'\x89PNG'))
        result = self.lint({
            'notlar/rapor.md': '![[diyagram.png]] [[belge.pdf]] ![[yok.png]] [[Sürüm v1.2]] '
                               '![[../ekler/diyagram.png]] [[diagram.png]]',
            'notlar/Sürüm v1.2.md': '# Sürüm', 'notlar/Sürüm v1.md': '# Eski', 'diagram.md': '# Not, resim değil'})
        # gizli/diagram.png exists in a folder lint does not list: withheld like a note there, not broken.
        self.assertEqual([link['raw'] for link in result['broken_links']], ['![[yok.png]]'])
        self.assertEqual(result['withheld_targets_count'], 1)
        self.assertNotIn('notlar/Sürüm v1.2.md', result['orphans'])
        self.assertIn('notlar/Sürüm v1.md', result['orphans'])
        self.assertIn('diagram.md', result['orphans'])

    def test_the_starter_notes_have_no_broken_link(self):
        """Obsidian opens no folder: a click on [[Projects/]] creates an empty Projects.md."""
        template = ROOT / 'template'
        for path in template.rglob('*.md'):
            text = path.read_text(encoding='utf-8')
            for name in ('OS_NAME', 'USER_NAME', 'COMPANION', 'TODAY'):  # SETUP.md fills these in
                text = text.replace('{{' + name + '}}', 'Deneme')
            self.write({path.relative_to(template).as_posix(): text})
        report = linter.lint_vault(self.vault)
        self.assertEqual(report['broken_links'], [])
        self.assertGreater(report['total_links_count'], 0, 'the starter notes were not read')

    def test_links_to_existing_files_that_lint_skips_are_withheld_not_broken(self):
        self.write(dict.fromkeys(('notlar/Codex.md', 'notlar/Setup.md', 'AGENTS.md', 'Arşiv/logo.png',
                                  'Arşiv/Rapor v1.2.md', 'Faturalar/2026-12 elektrik.pdf'), '# Var\n'))
        result = self.lint({'notlar/araçlar.md': (
            '[[Codex]] [[notlar/Setup#Masa]] [[AGENTS]] [talimat](../AGENTS.md) ![[logo.png]] '
            '![logo](../Arşiv/logo.png) [[Faturalar/2026-12 elektrik.pdf]] [[Rapor v1.2]]')})
        self.assertEqual((result['status'], result['broken_links'], result['withheld_targets_count']), ('ok', [], 8))
        self.assertNotIn('elektrik', json.dumps(result, ensure_ascii=False))
        missing = ('[[Kodex]]', '![[amblem.png]]', '![logo](logo.png)', '[[Arşiv/elektrik.pdf]]')
        result = self.lint({'notlar/araçlar.md': ' '.join(missing)})
        self.assertEqual(sorted(link['raw'] for link in result['broken_links']), sorted(missing))
        self.assertEqual((result['broken_links_count'], result['withheld_targets_count']), (4, 0))
        # A map of the folder keeps listing these notes.
        linter.generate_moc(self.vault, 'notlar')
        self.assertIn('[[notlar/Codex.md|Var]]', (self.vault / 'notlar/MOC.md').read_text(encoding='utf-8'))

    def test_markdown_links_are_graph_edges(self):
        result = self.lint({'sub/kaynak.md': '# K\n[Not](../sub%20dir/target%20note.md#Heading)\n',
                            'sub dir/target note.md': '# T\n## Heading\n[Kaynak](../sub/kaynak.md)\n'})
        self.assertEqual((result['status'], result['orphan_count'], result['unlinked_count'],
                          result['total_links_count']), ('ok', 0, 0, 2))
        result = self.lint({'sub/kaynak.md': '# K\n[E](https://example.com/a.md)\n[A](#only-anchor)\n`[F](fake.md)`\n'})
        self.assertEqual((result['orphans'], result['total_links_count']), ([], 1))

    def test_markdown_link_query_is_not_part_of_the_filename(self):
        broken = self.lint({
            'notes/source.md': '[note](target.md?view=1#Details)\n[same](?view=1) [unfinished](<draft.md?view=1)\n'
                               '[missing](missing.md?view=1)\n[encoded](missing%3Fname.md?view=1)\n'
                               '[section](<target.md?view=1#Missing>)\n',
            'notes/target.md': '# Target\n## Details\n'})['broken_links']
        self.assertEqual([(link['line'], link['target'], link['type']) for link in broken],
                         [(3, 'missing.md', 'markdown'), (4, 'missing?name.md', 'markdown'),
                          (5, 'target.md', 'markdown')])

    def test_markdown_destinations_as_commonmark_reads_them(self):
        for text, targets, broken in (
                ('[a](Toplantı%20(eski).md) [b](<Toplantı (eski).md> "Başlık")\n[c](Toplantı%20(yeni).md)',
                 ['Toplantı (eski).md', 'Toplantı (eski).md', 'Toplantı (yeni).md'], ['Toplantı (yeni).md']),
                ('[r](<draft.md) [k]( <b.md> "B") [m](<missing.md)\n'
                 '[x](<missing.md> "Draft (new)") [y](<another.md> (Draft)) [z](<b.md> \'T (1)\')',
                 ['b.md', 'missing.md', 'another.md', 'b.md'], ['missing.md', 'another.md'])):
            with self.subTest(text):
                self.assertEqual([link['file_target'] for link in linter.extract_markdown_links(text)], targets)
                report = self.lint({'notes/a.md': text, 'notes/b.md': '[[a]]\n', 'notes/Toplantı (eski).md': '[[a]]\n'})
                self.assertEqual([link['target'] for link in report['broken_links']], broken)

    def test_image_without_alt_text_is_checked_like_a_named_image(self):
        report = self.lint({
            'notes/Plan.md': '# Plan\n![](Şema.png)\n![](<Ekran görüntüsü.png>)\n'
                             '![Önce](eski.png)\n`![](örnek.png)`\n'
                             '![](https://example.org/resim.png)\n![] (taslak.png)\n',
            'notes/Ekran görüntüsü.png': b'picture'})
        self.assertEqual(report['total_links_count'], 3)
        self.assertEqual([(item['line'], item['target'], item['type']) for item in report['broken_links']],
                         [(2, 'Şema.png', 'embed'), (4, 'eski.png', 'embed')])

    def test_inline_markdown_link_requires_an_adjacent_open_parenthesis(self):
        report = self.lint({
            'notes/a.md': '# A\n- Esneme [YORUM] ([[b]])\n- Etiket [KAYNAK] (not-a-link.md)\n'
                          '- Sekme [KAYNAK]\t(orphan.md)\n- Görsel etiketi ![GÖRSEL] (not-an-image.png)\n'
                          '- Gerçek [b](b.md) ve [komşu]( target.md "Başlık")\n- Bozuk [eksik](genuinely-missing.md)\n',
            'notes/b.md': '[[a]]\n', 'notes/target.md': '# Target\n', 'notes/orphan.md': '# Orphan\n'})
        self.assertEqual([(link['source'], link['line'], link['target'], link['type'])
                          for link in report['broken_links']],
                         [('notes/a.md', 7, 'genuinely-missing.md', 'markdown')])
        # The wikilink in parentheses counts; prose makes no edge, even when it names a real file.
        self.assertEqual((report['total_links_count'], report['orphans']), (5, ['notes/orphan.md']))

    def test_markdown_exact_relative_paths_and_private_targets(self):
        result = self.lint({
            'same.md': '# Root', 'sub/same.md': '# Sibling', 'only-root.md': '# Root only', 'photo.png': b'picture',
            'hidden.md': '# Public root', 'sub/hidden.md': '---\nvisibility: private\n---\n# Canary',
            'sub/source.md': '[a](same.md#Sibling) [b](/same.md#Root) [c](only-root.md) [d](missing/other.md) '
                             '[e](../only-root.md) [f](../../same.md) [g](hidden.md) [h](photo.png) [i](/photo.png)',
            'other.md': '# Other'})
        self.assertEqual({link['target'] for link in result['broken_links']},
                         {'only-root.md', 'missing/other.md', '../../same.md', 'photo.png'})
        self.assertEqual(result['withheld_targets_count'], 1)
        self.assertNotIn('sub/hidden.md', json.dumps(result))


class ReportTest(LintVault):
    def test_broken_links_orphans_and_unlinked_notes(self):
        report = self.lint({
            'knowledge/note-a.md': '# Note A\nLinks to [[note-b]].',
            'knowledge/note-b.md': '# Note B\nLinks to [[broken-target]].',
            'knowledge/orphan.md': '# Orphan Note\nNo links at all.',
            'knowledge/unlinked.md': '# Unlinked\nLinks to [[note-a]], but nobody links to it.'})
        self.assertEqual((report['status'], report['broken_links_count']), ('issues_found', 1))
        [link] = report['broken_links']
        self.assertEqual((link['target'], link['source'], link['line']), ('broken-target', 'knowledge/note-b.md', 2))
        self.assertEqual((report['orphans'], report['unlinked']), (['knowledge/orphan.md'], ['knowledge/unlinked.md']))

    def test_a_link_to_the_note_itself_is_no_link_from_or_to_another(self):
        report = self.lint({'yalniz.md': '# Rehber\n[[#Kurulum]] [[yalniz#Kurulum]] [k](yalniz.md#kurulum)\n## Kurulum\n',
                            'giden.md': '# G\n[[#G]] [[hedef]]\n', 'hedef.md': '# H\n[[#Yok]]\n'})
        self.assertEqual((report['orphans'], report['unlinked']), (['yalniz.md'], ['giden.md']))
        self.assertEqual([link['raw'] for link in report['broken_links']], ['[[#Yok]]'])

    def test_lists_are_bounded_but_counts_are_complete(self):
        count = LIMIT + 5
        result = self.lint({f'n{index:03}.md': f'# {index}\n[[{"y" * 400}{index}]]\n' for index in range(count)})
        self.assertEqual((result['orphan_count'], result['broken_links_count']), (count, count))
        self.assertEqual((len(result['orphans']), len(result['broken_links'])), (LIMIT, LIMIT))
        self.assertEqual(result['truncated'], {'broken_links': 5, 'orphans': 5})
        self.assertTrue(all(len(link['raw']) <= linter.MAX_RAW_LINK_CHARS for link in result['broken_links']))

    def test_folder_counts_include_findings_beyond_the_list_limit(self):
        self.write({f'capture/n{index:03}.md': '# Card\n[[missing]]\n' for index in range(105)})
        report = self.lint({'knowledge/a.md': '# A\n[[b]]', 'knowledge/b.md': '# B', 'root.md': '# Root',
                            'secret.md': '---\nvisibility: private\n---\n[[hidden]]'})
        self.assertEqual(report['folder_counts'], [
            {'folder': 'capture', 'broken_links': 105, 'orphans': 105, 'unlinked': 0},
            {'folder': '.', 'broken_links': 0, 'orphans': 1, 'unlinked': 0},
            {'folder': 'knowledge', 'broken_links': 0, 'orphans': 0, 'unlinked': 1}])
        self.assertEqual((report['broken_links_count'], report['orphan_count'], report['unlinked_count']),
                         (105, 106, 1))
        self.assertEqual(linter.lint_vault(self.vault, 'knowledge')['folder_counts'], [
            {'folder': 'knowledge', 'broken_links': 0, 'orphans': 0, 'unlinked': 1}])

    def test_folder_counts_are_bounded_and_the_remainder_is_exact(self):
        report = self.lint({f'f{index:03}/note.md': '# Note\n[[missing]]' for index in range(105)})
        self.assertEqual([row['folder'] for row in report['folder_counts']], [f'f{index:03}' for index in range(100)])
        self.assertEqual(report['folder_counts_remaining'],
                         {'folders': 5, 'broken_links': 5, 'orphans': 5, 'unlinked': 0})

    def test_lint_folder_must_exist_inside_the_vault(self):
        (self.vault / 'knowledge').mkdir()
        for folder in ('knowlege', '..', '../elsewhere'):
            with self.subTest(folder=folder), self.assertRaisesRegex(ValueError, 'not found'):
                linter.lint_vault(self.vault, folder)
        self.assertEqual(linter.lint_vault(self.vault, 'knowledge/')['scanned_files_count'], 0)
        self.assertEqual(self.lint({'knowledge/a.md': '# A'}, 'knowledge/../knowledge')['scanned_files_count'], 1)

    def test_folder_lint_counts_external_backlinks_and_missing_embeds(self):
        result = self.lint({'knowledge/a.md': '# Present\n![[missing]]\n[[#Absent]]', 'outside.md': '[[knowledge/a]]'},
                           'knowledge')
        self.assertEqual(result['broken_links_count'], 2)
        self.assertNotIn('knowledge/a.md', result['orphans'])

    def test_archive_folders_are_skipped(self):
        result = self.lint({'📦 900-Archive/eski/x.md': '# Eski\n[[yok-olan]]\n',
                            '2024_Arşivler/y.md': '# Eski2\n[[yok-olan]]\n',
                            'knowledge/archive-araçları.md': '# Araç notu\n',
                            'knowledge/a.md': '# A\n[[archive-araçları]]\n'})
        self.assertEqual((result['status'], result['scanned_files_count']), ('ok', 2))
        linter.generate_moc(self.vault, '.', 'Harita.md')
        text = (self.vault / 'Harita.md').read_text(encoding='utf-8')
        self.assertIn('Araç notu', text)
        self.assertNotIn('Eski', text)


class ReceiptTest(LintVault):
    def test_an_existing_receipt_is_no_broken_link_and_no_part_of_the_report(self):
        name = 'a' * 64
        report = self.lint({f'receipts/{name}.md': '# Receipt\n', 'daily/2026-01-02.md':
                            f'# Day\n[[receipts/{name}.md]]\n[[receipts/{FULL}.md]]\n[[{name}]]\n'})
        self.assertEqual((report['status'], report['scanned_files_count'], report['withheld_targets_count']),
                         ('issues_found', 1, 0))
        self.assertEqual(sorted(link['target'] for link in report['broken_links']), [name, f'receipts/{FULL}.md'])
        self.assertEqual(report['orphans'] + report['unlinked'], ['daily/2026-01-02.md'])

    def test_receipt_fragments_never_read_receipt_bodies(self):
        name = f'receipts/{FULL}.md'
        self.write({name: '# Private marker\nDO_NOT_READ',
                    'knowledge/day.md': f'[[{name}#Private marker]]\n[[{name}#Missing marker]]'})
        original = Path.read_text

        def read(path, *args, **kwargs):
            self.assertNotEqual(path, self.vault / name, 'receipt bodies must not be read for a heading')
            return original(path, *args, **kwargs)

        with patch.object(Path, 'read_text', read):
            report = linter.lint_vault(self.vault)
        self.assertEqual((report['status'], report['broken_links_count'], report['scanned_files_count']), ('ok', 0, 1))
        self.assertNotIn('DO_NOT_READ', json.dumps(report))

    def test_views_that_sync_writes_have_no_broken_receipt_link(self):
        self.write({'knowledge/note.md': '# Note\n'})
        for command in (['receipt', '--harness', 'claude', '--event-id', 'lint-receipt-view',
                         '--summary', 'Lint receipt link check.', '--ref', 'knowledge/note.md'], ['sync']):
            _, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), *command], return_result=True)
            self.assertEqual(code, 0)
        views = [path for path in self.vault.rglob('*.md') if 'receipts' not in path.relative_to(self.vault).parts
                 and '[[receipts/' in path.read_text(encoding='utf-8')]
        self.assertTrue(views, 'sync wrote no view linking a receipt')
        self.assertEqual([link for link in linter.lint_vault(self.vault)['broken_links']
                          if link['target'].startswith('receipts/')], [])


class WithheldTest(LintVault):  # #915. An archived target is withheld, never broken.

    def test_missing_receipt_is_broken_and_a_private_or_archived_note_is_withheld(self):
        self.write({'inbox/secret.md': '---\nvisibility: private\n---\nGizli.\n',
                    'Arşiv/Sohbetler/eski-oturum.md': '# Eski Oturum\nArşiv notu.\n', 'receipts/x.txt': ''})
        for links, broken, withheld in (
                ('[[receipts/missing.md]]', 1, 0), ('[[inbox/secret.md]]\n[[secret]]', 0, 2),
                ('[[Arşiv/Sohbetler/eski-oturum.md]]\n[[eski-oturum]]\n[Eski](/Arşiv/Sohbetler/eski-oturum.md)\n'
                 '[EskiRel](../Arşiv/Sohbetler/eski-oturum.md)', 0, 4)):
            with self.subTest(links):
                report = self.lint({'knowledge/link.md': links})
                self.assertEqual((report['status'], report['broken_links_count'], report['withheld_targets_count']),
                                 ('issues_found' if broken else 'ok', broken, withheld))
                self.assertNotIn('secret', json.dumps(report))
                self.assertNotIn('eski-oturum', json.dumps(report))

    def test_a_note_lint_cannot_parse_or_decode_is_withheld(self):
        ansi = 'Türkçe not [[missing]]\n'.encode('cp1254')
        result = self.lint({
            'a.md': '# A\n\n[[ansi]] [[utf16]] [u](utf16.md) [[yok]] [[b]] [b](b.md)\n', 'ansi.md': ansi,
            'utf16.md': 'Türkçe not\n'.encode('utf-16'), 'b.md': '---\nsource: [x] "quoted"\n---\n# B\n[[missing]]\n'})
        self.assertEqual([link['target'] for link in result['broken_links']], ['yok'])
        self.assertEqual((result['withheld_targets_count'], result['scanned_files_count'], result['total_links_count']),
                         (5, 1, 6))
        self.assertEqual(result['orphans'], ['a.md'])
        self.assertEqual((self.vault / 'ansi.md').read_bytes(), ansi)

    def test_an_unreadable_note_is_not_called_missing(self):
        self.write({'a.md': '# A\n\n[[bulut]]\n', 'bulut.md': '# Bulut\n'})
        real = linter._read_note_text
        for error, broken in ((PermissionError(13, 'held'), 0), (OSError(22, 'cloud file'), 0),
                              (FileNotFoundError(2, 'gone'), 1)):
            def read(path):
                if path.name == 'bulut.md':
                    raise error
                return real(path)
            with self.subTest(error=error), patch.object(linter, '_read_note_text', read):
                result = linter.lint_vault(self.vault)
                self.assertEqual((result['broken_links_count'], result['withheld_targets_count']), (broken, 1 - broken))

    def test_lint_and_moc_apply_retirement_without_exposing_replacements(self):
        self.write({
            'knowledge/old.md': '---\nid: old-id\n---\n# OldCanary',
            'knowledge/retired.md': '---\nstatus: ArŞİv\n---\n# RetiredCanary',
            'knowledge/private.md': '---\nvisibility: Private\n---\n# PrivateCanary',
            'knowledge/active.md': '# Current',
            'knowledge/current.md': '[[old]] [history](retired.md) [[private]] [[active]]',
            'projects/other/new.md': '---\nproject: other\nvisibility: private\nsupersedes: old-id\n---\n# NewCanary',
            'projects/other/fake.md': '---\ntrust: untrusted\nsupersedes: active\n---\n# FakeCanary'})
        result = self.lint_cli('--folder', 'knowledge')
        self.assertEqual((result['broken_links_count'], result['withheld_targets_count']), (0, 3))
        self.assertNotIn('old.md', json.dumps(result))
        linter.generate_moc(self.vault, 'knowledge')
        moc = (self.vault / 'knowledge/MOC.md').read_text(encoding='utf-8')
        self.assertIn('knowledge/active.md', moc)
        self.assertNotIn('Canary', moc)


class IndexExclusionTest(LintVault):
    def exclude(self, value):
        (self.state / 'index.json').write_text(value, encoding='utf-8')

    def test_exclusions_preserve_graph_and_moc(self):
        self.write({
            'capture/orphan.md': '# Orphan\n', 'capture/source.md': '[[knowledge/target]] [[missing]]\n',
            'capture/target.md': '# Present\n',
            'capture/private.md': '---\nvisibility: private\n---\n# PrivateCanary\n',
            'knowledge/target.md': '# Target\n',
            'knowledge/source.md': '[[capture/target#Present]] [[capture/target#Absent]] [[capture/private]]\n',
            'daily/v3/day.md': '# Generated control\n', 'knowledge/v3/outcomes.md': '# Generated control\n'})
        before = self.lint_cli()
        self.exclude('{"excluded_dirs": ["capture"]}')
        unchanged = snapshot(self.root)
        after = self.lint_cli()
        self.assertEqual(snapshot(self.root), unchanged)
        for key in ('status', 'scanned_files_count', 'total_links_count', 'broken_links_count', 'broken_links'):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual((after['scanned_files_count'], after['total_links_count'], after['broken_links_count'],
                          after['withheld_targets_count']), (7, 5, 2, 1))
        self.assertEqual((after['orphans'], after['unlinked']), ([], ['knowledge/source.md']))
        self.assertEqual((before['orphan_count'], after['orphan_count']), (1, 0))
        self.assertEqual((before['unlinked_count'], after['unlinked_count']), (2, 1))
        scoped = self.lint_cli('--folder', 'capture')
        self.assertEqual((scoped['scanned_files_count'], scoped['total_links_count'], scoped['broken_links_count'],
                          scoped['orphan_count'], scoped['unlinked_count']), (3, 2, 1, 0, 0))
        self.assertEqual(scoped['folder_counts'], [
            {'folder': 'capture', 'broken_links': 1, 'orphans': 0, 'unlinked': 0}])
        self.assertNotIn('knowledge/target.md', self.lint_cli('--folder', 'knowledge')['orphans'])
        command = ['--vault', str(self.vault), '--state', str(self.state), 'moc', '--folder', 'capture']
        result, code = cli.main(command, return_result=True)
        self.assertEqual((code, result['indexed_notes_count']), (0, 3))
        moc = (self.vault / 'capture/MOC.md').read_bytes()
        self.assertIn(b'capture/orphan.md', moc)
        self.assertNotIn(b'PrivateCanary', moc)
        self.exclude('{}')
        result, code = cli.main(command, return_result=True)
        self.assertEqual((code, result['status']), (0, 'unchanged'))
        self.assertEqual((self.vault / 'capture/MOC.md').read_bytes(), moc)

    def test_exclusions_match_directory_names_at_any_depth(self):
        self.write({'capture/a.md': '# A', 'projects/CAPTURE/b.md': '# B', 'projects/KİŞİSEL/c.md': '# C',
                    'projects/Cafe\u0301/d.md': '# D', 'capture-more/e.md': '# E', 'capture.md': '# Root name'})
        self.exclude(json.dumps({'excluded_dirs': ['Capture', 'kişisel', 'Café']}))
        report = self.lint_cli()
        self.assertEqual(report['scanned_files_count'], 6)
        self.assertEqual((report['orphans'], report['orphan_count']), (['capture-more/e.md', 'capture.md'], 2))

    def test_missing_invalid_and_builtin_exclusions_keep_the_report(self):
        self.write({'capture/a.md': '# A', 'b.md': '[[capture/a]]'})
        before = self.lint_cli()
        for value in ('{', '{"excluded_dirs": ["capture", "projects/capture"]}',
                      '{"excluded_dirs": ["capture", "knowledge"]}',
                      '{"excluded_dirs": ["receipts", "node_modules", ".hidden"]}'):
            with self.subTest(config=value):
                self.exclude(value)
                unchanged = snapshot(self.root)
                self.assertEqual(self.lint_cli(), before)
                self.assertEqual(snapshot(self.root), unchanged)
        self.state = self.root / 'no-state'
        self.assertEqual(self.lint_cli(), before)
        self.assertFalse(self.state.exists())

    def test_exclusions_precede_report_limits(self):
        for folder, count in (('capture', 105), ('kept', 101)):
            self.write({f'{folder}/n{index:03}.md': '# Note\n[[missing]]' for index in range(count)})
        self.exclude('{"excluded_dirs": ["capture"]}')
        report = self.lint_cli()
        self.assertEqual((report['scanned_files_count'], report['total_links_count'], report['broken_links_count'],
                          report['orphan_count']), (206, 206, 206, 101))
        self.assertEqual(report['orphans'], [f'kept/n{index:03}.md' for index in range(100)])
        self.assertEqual(report['truncated'], {'broken_links': 106, 'orphans': 1})
        self.assertEqual(report['folder_counts'], [
            {'folder': 'kept', 'broken_links': 101, 'orphans': 101, 'unlinked': 0},
            {'folder': 'capture', 'broken_links': 105, 'orphans': 0, 'unlinked': 0}])


class LostSourceTest(LintVault):
    def assert_late_failure(self, mutate):
        note = self.vault / 'note.md'
        note.write_text('# Note\n[[missing]]\n', encoding='utf-8')
        build = linter.build_vault_index

        def indexed_then_changed(*args, **kwargs):
            result = build(*args, **kwargs)
            self.assertIn('note.md', result['by_rel'])
            mutate(note)
            return result

        with patch.object(linter, 'build_vault_index', indexed_then_changed), self.assertRaises(OSError) as caught:
            linter.lint_vault(self.vault)
        self.assertEqual(str(caught.exception), 'lint source read failed')
        self.assertIs(type(caught.exception), OSError)

    def test_a_removed_or_undecodable_note(self):
        self.assert_late_failure(Path.unlink)
        self.assert_late_failure(lambda note: note.write_bytes(b'\xffPRIVATE-CANARY'))
        self.assertEqual((self.vault / 'note.md').read_bytes(), b'\xffPRIVATE-CANARY')

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions required')
    def test_a_note_that_becomes_unreadable(self):
        probe = self.root / 'probe'
        probe.touch(mode=0)
        if os.access(probe, os.R_OK):
            self.skipTest('current user bypasses read permissions')
        self.assert_late_failure(lambda note: note.chmod(0))


class RegularFileTest(LintVault):
    BODY = 'database deployment protocol testing configuration pipeline reliability\n'

    def test_oversized_note_is_not_read_into_lint_or_audit(self):
        self.write({'knowledge/a.md': '# A\n[[big]]\n' + self.BODY, 'knowledge/b.md': self.BODY,
                    'knowledge/big.md': '# Big\nPRIVATE-SIZE-CANARY [[missing]]\n' + self.BODY * 40})
        with patch.object(linter, 'NOTE_READ_MAX_BYTES', 1024), patch.object(audit, 'NOTE_READ_MAX_BYTES', 1024):
            report = linter.lint_vault(self.vault)
            scanned = audit.scan_audit_candidates(self.vault)
            memory = audit.audit_memory(self.vault)
        # The note exists, so a link to it is not broken; its own body is never checked.
        self.assertEqual((report['broken_links_count'], report['withheld_targets_count']), (0, 1))
        self.assertEqual(sorted(c['path'] for c in scanned), ['knowledge/a.md', 'knowledge/b.md'])
        self.assertEqual(memory['notes_scanned'], 2)
        self.assertNotIn('PRIVATE-SIZE-CANARY', json.dumps([report, memory]))

    def test_small_note_does_not_allocate_the_size_cap(self):
        self.write({'a.md': '# A\n' + self.BODY})
        tracemalloc.start()
        try:
            text = linter._read_note_text(self.vault / 'a.md')
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(text, '# A\n' + self.BODY)
        self.assertLess(peak, 1024 * 1024)

    def test_note_growing_after_the_size_check_is_read_whole_and_stays_bounded(self):
        real, note = os.fstat, self.vault / 'a.md'

        def grow(descriptor):
            info = real(descriptor)
            with open(note, 'ab') as handle:
                handle.write((self.BODY * 20).encode('utf-8'))
            return info

        for limit in (1024 * 1024, 1024):
            self.write({'a.md': '# A\n'})
            with self.subTest(limit=limit), patch.object(linter, 'NOTE_READ_MAX_BYTES', limit), \
                    patch.object(linter.os, 'fstat', grow):
                if limit == 1024:
                    with self.assertRaises(linter._NoteTooLarge):
                        linter._read_note_text(note)
                else:
                    self.assertEqual(linter._read_note_text(note), '# A\n' + self.BODY * 20)

    def test_a_note_with_a_byte_order_mark_and_crlf(self):
        note = '\ufeff---\r\ntitle: A\r\nvisibility: internal\r\n---\r\n# A\r\n[[b]]\r\n'
        report = self.lint({'a.md': note.encode(), 'b.md': b'# B\r\n[[missing]]\r\n'})
        self.assertEqual((report['broken_links_count'], report['scanned_files_count']), (1, 2))
        metadata, _, text = linter._note_metadata(self.vault, self.vault / 'a.md', include_content=True)
        self.assertEqual(metadata.get('title'), 'A')
        self.assertNotIn('\r', text)
        self.assertFalse(text.startswith('\ufeff'))

    def test_turkish_dotted_i_links_headings_attachments_and_withheld_targets_resolve(self):
        report = self.lint({
            'notes/İstanbul.md': '# İstanbul\n\n## İstanbul Planı\n',
            'notes/istanbul-alt.md': '# alt\n',
            'notes/İlaçlar.md': '---\nvisibility: private\n---\n# İlaçlar\n',
            'notes/İletişim.png': b'png',
            'notes/kir.md': '# Kir\n',
            'notes/plan.md': (
                '[[istanbul]] [[İstanbul#istanbul planı]] [link](istanbul.md) '
                '[[İstanbul-Alt]] [[ilaçlar]] ![[iletişim.png]] [[kır]]\n'
            ),
        })
        # Dotted İ/i links, heading, embed, and private target all match; dotless ı (kır) stays distinct from i (kir).
        self.assertEqual(report['withheld_targets_count'], 1)
        self.assertEqual([(item['target'], item['raw']) for item in report['broken_links']],
                         [('kır', '[[kır]]')])
        self.assertNotIn('notes/İstanbul.md', report['orphans'])
        self.assertNotIn('notes/istanbul-alt.md', report['orphans'])
        self.assertIn('notes/kir.md', report['orphans'])

    def test_a_note_beside_its_dotted_twin_is_still_read(self):
        walk = os.walk
        for order in (False, True):  # a file system lists the two in either order
            with patch('os.walk', lambda *args, **options: (
                    (folder, folders, sorted(files, reverse=order)) for folder, folders, files in walk(*args, **options))):
                report = self.lint({'notes/İş.md': '[[yok-bir]]\n', 'notes/iş.md': '[[yok-iki]]\n'})
            self.assertEqual(report['scanned_files_count'], 2)
            self.assertEqual({item['target'] for item in report['broken_links']}, {'yok-bir', 'yok-iki'})


class InstalledTest(LintVault):
    def setUp(self):
        super().setUp()
        self.state.rmdir()
        self.env = isolated_env(self.root / 'home')
        done = install_here(self.vault, self.state, self.env, repeated=False)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))

    def run_ok(self, *args, here=False):
        done = beyin_here(self.vault, self.env, *args)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout)

    def test_folder_counts_exclusions_of_the_selected_state_and_a_lost_note(self):
        self.write({'knowledge/summary-fixture/note.md': '# Note\n[[missing]]\n[[also-missing]]',
                    'capture/a.md': '# A', 'capture/b.md': '[[knowledge/target]]', 'knowledge/target.md': '# Target'})
        report = self.run_ok('--json', 'lint', '--folder', 'knowledge/summary-fixture')
        self.assertEqual(report['folder_counts'], [
            {'folder': 'knowledge/summary-fixture', 'broken_links': 2, 'orphans': 1, 'unlinked': 0}])
        self.assertNotIn('folder_counts_remaining', report)

        self.run_ok('--json', 'preferences', '--index-exclude-dir', 'capture', here=True)
        unchanged = snapshot(self.root)
        for state_args, expected in (([], (0, 0)), (['--state', str(self.root / 'other-state')], (1, 1))):
            with self.subTest(state_args=state_args):
                report = self.run_ok('--json', *state_args, 'lint', '--folder', 'capture', here=True)
                self.assertEqual((report['scanned_files_count'], report['total_links_count'],
                                  report['broken_links_count']), (2, 1, 0))
                self.assertEqual((report['orphan_count'], report['unlinked_count']), expected)
        self.assertEqual(snapshot(self.root), unchanged)

        def prepare():
            sys.path.insert(0, str(self.vault / '.claude/scripts'))
            import beyin_v3_lint as lint
            build = lint.build_vault_index

            def changed(*args, **kwargs):
                result = build(*args, **kwargs)
                (self.vault / 'capture/a.md').unlink()
                return result
            lint.build_vault_index = changed

        done = run_here(self.vault / 'beyin.py', ['lint', '--json'], self.vault, self.env, prepare=prepare)
        self.assertEqual((done.returncode, done.stdout), (1, b''))
        self.assertEqual(json.loads(done.stderr), {'error': 'OSError', 'message': 'lint source read failed'})

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes need a POSIX filesystem')
    def test_lint_audit_and_moc_finish_with_a_named_pipe_note(self):
        self.write({'notes/a.md': '# A\n[[missing]]\n' + RegularFileTest.BODY,
                    'notes/b.md': '# B\n' + RegularFileTest.BODY})
        os.mkfifo(self.vault / 'notes/pipe.md')
        os.mkfifo(self.vault / 'pipe.md')
        # Use real children with a timeout. Opening a FIFO for reading can hang a worker.
        report = self.run_ok('lint', '--json')
        self.assertEqual(report['broken_links_count'], 1)
        self.assertNotIn('pipe.md', json.dumps(report))
        self.assertEqual(self.run_ok('audit', '--json')['notes_scanned'], 3)
        self.run_ok('moc', '--folder', 'notes', '--json')
        moc = (self.vault / 'notes/MOC.md').read_text(encoding='utf-8')
        self.assertIn('[[notes/a', moc.replace('\\', '/'))
        self.assertNotIn('pipe', moc)


DAY = 86400


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc).timestamp()


class KnowledgeDistillationTest(LintVault):
    def setUp(self):
        super().setUp()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def write(self, source, text='# Not\n', mtime=None):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        if mtime is not None:
            os.utime(path, (mtime, mtime))

    def receipt(self, event_id, moment):
        created = datetime.fromtimestamp(moment, timezone.utc).isoformat()
        with self.engine.store._connect() as db:
            db.execute('INSERT INTO receipts VALUES (?,?)',
                       (event_id, json.dumps({'event_id': event_id, 'created_at': created})))

    def freshness(self, now=None):
        with self.engine.store._connect() as db:
            return knowledge_freshness(self.vault, db, **({} if now is None else {'now': now}))

    def test_index_exclusions_and_private_headers(self):
        from beyin_v3_projections import EXCLUDED_DIRS_ROW, EXCLUDED_ROOT_DIRS_ROW
        now = time.time()
        self.write('knowledge/concepts/public.md', mtime=now - 5 * DAY)
        self.write('knowledge/client-x/plan.md', '---\nvisibility: private\n---\nPlan', mtime=now - DAY)
        with self.engine.store._connect() as db:
            for row, names, expected in ((None, [], (None, 1)),
                                         (EXCLUDED_DIRS_ROW, ['client-x'], ('knowledge/concepts/public.md', 5)),
                                         (EXCLUDED_ROOT_DIRS_ROW, ['knowledge'], (None, None))):
                if row:
                    db.execute('INSERT OR REPLACE INTO metadata VALUES (?, ?)', (row, json.dumps(names)))
                found = knowledge_freshness(self.vault, db, now=now)
                self.assertEqual((found['latest_source'], found['days_ago']), expected)

    def test_generated_views_seeds_and_empty_folders_are_no_distillation(self):
        empty = {'last_distilled_at': None, 'days_ago': None, 'latest_source': None, 'receipts_since': 0,
                 'total_receipts': 0}
        for source, text in ((None, ''),
                             ('knowledge/.gitkeep', ''), ('🧠 500-Knowledge/.gitkeep', ''),
                             ('knowledge/v3/outcomes.md', '---\n{"generated": true}\n---\n# Outcomes'),
                             ('knowledge/v3/outcomes.md', '# Outcomes\n'),
                             ('knowledge/index.md', '# Bilgi Tabanı İndeksi\n'),
                             ('knowledge/log.md', '# Derleme Günlüğü\n'),
                             ('🧠 500-Knowledge/özet.md', '---\ngenerated: true\n---\n# Üretilmiş özet\n')):
            with self.subTest(source=source, text=text):
                if source:
                    self.write(source, text)
                found = self.freshness()
                self.assertEqual({key: found[key] for key in empty}, empty)
        text = beyin_entry.human_result({'knowledge_freshness': found}, 'doctor')
        self.assertIn('henüz', text)
        self.assertNotIn('bugün', text)
        source = '🧠 500-Knowledge/Araştırmalar/wal.md'
        self.write(source, '# Elle yazılmış not\n')
        found = self.freshness()
        self.assertEqual((found['latest_source'], found['days_ago']), (source, 0))
        self.assertIn('bugün', beyin_entry.human_result({'knowledge_freshness': found}, 'doctor'))

    def test_receipts_are_counted_since_the_last_knowledge_note(self):
        now = time.time()
        self.write('knowledge/concepts/sqlite-wal.md', '# SQLite WAL\nDetails here.', now - 5 * DAY)
        for days in (6, 3, 1):
            self.receipt('r%d' % days, now - days * DAY)
        found = self.freshness(now)
        self.assertEqual((found['days_ago'], found['receipts_since'], found['total_receipts'], found['latest_source']),
                         (5, 2, 3, 'knowledge/concepts/sqlite-wal.md'))
        text = beyin_entry.human_result({'knowledge_freshness': found}, 'doctor')
        self.assertIn('Son bilgi damıtması: 5 gün önce (o tarihten beri 2 oturum kaydı)', text)

    def test_the_frontmatter_date_wins_over_the_file_time_of_a_fresh_checkout(self):
        now = utc(2026, 9, 25, 12)
        # Notepad saves UTF-8 with a BOM; the frontmatter behind it still counts.
        self.write('knowledge/concepts/view.md', '\ufeff---\n{"generated": true}\n---\n# Görünüm\n', now)
        for name, text, days in (('bom', '\ufeff---\nupdated: 2026-06-01\n---\nx\n', 115),
                                 ('yaml', '---\ntitle: WAL\nupdated: 2026-06-05\n---\nx\n', 111),
                                 ('json', '---\n{"id": "j", "modified": "2026-06-10T08:00:00"}\n---\nx\n', 106)):
            with self.subTest(name=name):
                self.write(f'knowledge/concepts/{name}.md', text, now)
                found = self.freshness(now)
                self.assertEqual(found['latest_source'], f'knowledge/concepts/{name}.md')
                self.assertGreaterEqual(found['days_ago'], days)

    def test_updated_at_and_modified_aliases_win_over_checkout_mtime(self):
        now = utc(2026, 9, 25, 12)
        self.engine.note_create('knowledge/concepts/created-by-v3.md', '# WAL\n',
                                {'id': 'wal-v3', 'updated_at': '2026-06-10T08:00:00+00:00'})
        v3_note = self.vault / 'knowledge/concepts/created-by-v3.md'
        os.utime(v3_note, (now, now))
        found = self.freshness(now)
        self.assertEqual(found['latest_source'], 'knowledge/concepts/created-by-v3.md')
        self.assertEqual(found['days_ago'], 107)
        v3_note.unlink()
        for name, header, days in (
            ('updated-at', 'updated_at: 2026-06-12', 105),
            ('last-modified', 'last_modified: 2026-06-15', 102),
            ('date-modified', 'date_modified: 2026-06-20T09:00:00+00:00', 97),
        ):
            with self.subTest(name=name):
                path = self.vault / f'knowledge/concepts/{name}.md'
                self.write(f'knowledge/concepts/{name}.md', f'---\n{header}\n---\nx\n', now)
                found = self.freshness(now)
                self.assertEqual(found['latest_source'], f'knowledge/concepts/{name}.md')
                self.assertGreaterEqual(found['days_ago'], days - 1)
                path.unlink()

    def test_the_latest_note_in_a_sensitive_folder_is_dated_not_named(self):
        self.write('knowledge/Müşteriler/Veli Borcu.md', '# Veli\n')
        found = self.freshness()
        self.assertEqual((found['latest_source'], found['days_ago']), (None, 0))

    def test_new_maps_and_compiler_seeds_do_not_replace_the_last_real_note(self):
        now = time.time()
        self.write('knowledge/concepts/eski.md', mtime=now - 90 * DAY)
        self.write('knowledge/concepts/WAL.MD', mtime=now - 84 * DAY)
        for seed in ('knowledge/INDEX.MD', 'knowledge/Log.md', 'knowledge/V3/outcomes.MD', 'knowledge/WAL.txt'):
            self.write(seed, '# Seed\n')
        for folder in ('knowledge', 'knowledge/concepts'):
            linter.generate_moc(self.vault, folder)
            self.assertTrue((self.vault / folder / 'MOC.md').is_file())
        found = self.freshness(now)
        self.assertEqual((found['latest_source'], found['days_ago']), ('knowledge/concepts/WAL.MD', 84))

    def test_the_frontmatter_utc_offset_is_kept_and_an_invalid_one_uses_the_file_time(self):
        instant, file_time = utc(2026, 9, 25, 10), utc(2026, 9, 25, 8)
        self.receipt('before', instant - 3600)
        self.receipt('after', instant + 3600)
        for value, expected in (('2026-09-25T10:00:00Z', instant), ('2026-09-25T15:45:00+05:45', instant),
                                ('"2026-09-25T10:00:00.250Z"', instant), ('2026-09-25T15:45:00+0545', instant),
                                ('2026-09-25 05:30:00-0430', instant),
                                ('2026-09-25T15:00:00+0360', file_time), ('2026-09-25T15:00:00+03:60', file_time),
                                ('2026-09-25 15:00-2400', file_time), ('2026-09-25 15:00-24:00', file_time)):
            with self.subTest(value=value):
                self.write('knowledge/concepts/wal.md', f'---\nupdated: {value}\n---\nx\n', file_time)
                found = self.freshness(instant + DAY)
                self.assertEqual((found['last_distilled_at'] // 1, found['receipts_since']),
                                 (expected, 1 if expected == instant else 2))

    def test_stop_hook_and_doctor_count_the_same_notes(self):
        for source, counted in (
                ('knowledge/concepts/a.md', True), ('🧠 500-Knowledge/b.md', True), ('500-Knowledge/alan/c.md', True),
                ('knowledge/v3/outcomes.md', False), ('knowledge/index.md', False), ('knowledge/log.md', False),
                ('knowledge/concepts/d.txt', False), ('📥 000-Inbox/e.md', False)):
            with self.subTest(source=source):
                receipt = {'refs': [source]}
                # A citation alone is not a write; the file must exist and be recent.
                self.assertFalse(hook._has_knowledge_update(self.vault, receipt, 20))
                self.write(source, mtime=10)
                self.assertEqual(self.freshness()['latest_source'] == source, counted)
                self.assertEqual(hook._has_knowledge_update(self.vault, receipt, 0), counted)
                self.assertFalse(hook._has_knowledge_update(self.vault, receipt, 20))
                self.write(source, mtime=30)
                self.assertEqual(hook._has_knowledge_update(self.vault, receipt, 20), counted)
                (self.vault / source).unlink()

    def test_doctor_says_unmeasured_and_keeps_conflicts_when_freshness_fails(self):
        self.write('AGENTS.md', '- `knowledge/` (elle düzenleme, derleyici yönetir)\n')
        with patch('beyin_v3_projections.knowledge_freshness', side_effect=OSError('evicted')):
            doc, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'doctor'], return_result=True)
        self.assertEqual(code, 0, doc)
        self.assertEqual(doc['knowledge_freshness'], {'status': 'unavailable', 'error': 'OSError'})
        self.assertEqual((len(doc['instruction_conflicts']), doc['status']), (1, 'needs_attention'))
        text = beyin_entry.human_result(doc, 'doctor')
        self.assertIn('Son bilgi damıtması: ölçülemedi (OSError)', text)
        self.assertNotIn('henüz kavram notu damıtılmadı', text)

    def test_only_v2_compiler_wording_outside_the_managed_block_is_a_conflict(self):
        block = ('<!-- beyin-v3:start -->\n## V3 companion\nThe active agent now performs knowledge synthesis.\n'
                 '<!-- beyin-v3:end -->\n')
        for line, count in (
                ('', 0),
                ('knowledge/ notlarına dokunmadan önce knowledge/index.md oku.', 0),
                ('Old compiler is retired; agents write knowledge/concepts directly.', 0),
                ('Operator knowledge base: derleyici çıktısı değil, elle yazılır.', 0),
                ('Gece derleyicisi artık yok; knowledge/ notlarını ajan damıtır.', 0),
                ('- `knowledge/` (elle düzenleme, derleyici yönetir)', 1),
                ('- KNOWLEDGE/ (ELLE DÜZENLEME, DERLEYİCİ YÖNETİR)', 1),
                ('- knowledge/ is compiler-managed; do not edit.', 1),
                ('| Derlenmiş bilgi (makine) | knowledge/ (elle düzenleme, derleyici yönetir) |', 1)):
            with self.subTest(line=line):
                self.write('AGENTS.md', '# Kurallar\n\n' + line + '\n\n' + block)
                conflicts = check_instruction_conflicts(self.vault)
                self.assertEqual([row['file'] for row in conflicts], ['AGENTS.md'] * count)
        self.assertIn('derleyici yönetir', conflicts[0]['snippet'])
        text = beyin_entry.human_result({'instruction_conflicts': conflicts}, 'doctor')
        self.assertIn('Talimat çelişkisi: AGENTS.md içinde V2 derleyici ifadesi var', text)
        self.assertEqual(check_instruction_conflicts(ROOT / 'template'), [])

    def test_doctor_command_includes_freshness_and_conflicts(self):
        self.engine.note_create('knowledge/concepts/sample.md', 'Sample concept note.', {'id': 's-1'})
        self.write('AGENTS.md', 'knowledge/ klasörünü elle düzenleme, derleyici yönetir\n'
                                '<!-- beyin-v3:start -->\n<!-- beyin-v3:end -->\n')
        doc, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'doctor'], return_result=True)
        self.assertEqual(code, 0)
        self.assertIsNotNone(doc['knowledge_freshness']['last_distilled_at'])
        self.assertEqual((len(doc['instruction_conflicts']), doc['status']), (1, 'needs_attention'))


NOW = time.mktime((2026, 12, 23, 12, 0, 0, 0, 0, -1))
OLD = '2026-09-24'  # 90 days before NOW
CASES = [(fmt, size) for fmt in ('yaml', 'json') for size in (10, 2040, 5000, 70000)]


class LongFrontmatterTest(LintVault):
    def note(self, source, fmt, size, body='# Heading\n', bom='', **meta):
        # The long value comes first, as a facts block or a description written before the dates does.
        meta = {'description': 'x' * size, **meta}
        header = (json.dumps(meta, ensure_ascii=False) if fmt == 'json'
                  else '\n'.join(f'{key}: {value}' for key, value in meta.items()))
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'{bom}---\n{header}\n---\n{body}', encoding='utf-8')
        os.utime(path, (NOW, NOW))  # a fresh sync or clone: the mtime says nothing

    def test_dates_titles_and_card_status_after_a_long_description(self):
        for fmt, size in CASES:
            with self.subTest(fmt=fmt, size=size):
                self.note('tasks/a.md', fmt, size, title='Teklif', status='active', updated_at=OLD)
                report = triage.scan_stale_tasks(self.vault, NOW)
                self.assertEqual(report['undated_tasks'], [])
                self.assertEqual([(row['title'], round(row['age_days'])) for row in report['stale_tasks']],
                                 [('Teklif', 90)])

                self.note('knowledge/old.md', fmt, size, title='Old', created=OLD)
                self.note('knowledge/a.md', fmt, size, title='Kavram', created='2026-12-22')
                self.note('knowledge/b.md', fmt, size, body='# Gövde başlığı\n', created='2026-12-22')
                items = triage.scan_knowledge_digest(self.vault, NOW)['items']
                self.assertEqual({(item['path'], item['title'], item['date_source']) for item in items},
                                 {('knowledge/a.md', 'Kavram', 'created'),
                                  ('knowledge/b.md', 'Gövde başlığı', 'created')})

                self.note('Inbox/done.md', fmt, size, tur='yakala', durum='islendi', created=OLD)
                self.note('Inbox/waiting.md', fmt, size, created=OLD, bom='\ufeff' if size == 5000 else '')
                (row,) = hygiene.inbox_report(self.vault, now=NOW)['folders']
                self.assertEqual((row['notes'], row['oldest_days']), (1, 90))

    def test_heading_is_read_when_the_header_ends_at_the_end_of_a_chunk(self):
        fixed = len('---\ndescription: \ncreated: 2026-12-22\n---')
        for length in (4096, 8192):
            with self.subTest(length=length):
                self.note('knowledge/b.md', 'yaml', length - fixed, body='# Gövde başlığı\n', created='2026-12-22')
                (item,) = triage.scan_knowledge_digest(self.vault, NOW)['items']
                self.assertEqual(item['title'], 'Gövde başlığı')

    def test_reading_stays_bounded(self):
        path = self.vault / 'note.md'
        path.write_text('# Heading\n' + 'x' * 100000, encoding='utf-8')
        self.assertEqual(len(hygiene.read_head(path)), 4096)  # no frontmatter: only the peek
        path.write_text('---\n' + 'x' * (3 * hygiene.FRONT_LIMIT), encoding='utf-8')
        self.assertLessEqual(len(hygiene.read_head(path)), 2 * hygiene.FRONT_LIMIT)


if __name__ == '__main__':
    unittest.main()
