"""Doctor reports dead links and unreadable instruction files without changing status (#94)."""
import errno
import json
import os
from pathlib import Path
import sys
import unicodedata
import unittest
from unittest.mock import Mock, patch

from v3_product_test import InstalledVault, VaultCase
from v3_package_helpers import ROOT, snapshot

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion  # noqa: E402
import beyin_v3_projections as projections  # noqa: E402
import beyin_v3_references as references  # noqa: E402

COMPANION = '🔮 850-Companion'
EMPTY = {'checked_files': 0, 'dead_count': 0, 'dead': [], 'truncated': False}

class ReferenceCase(VaultCase):
    NAME = 'Örnek Beyin'

    def symlink(self, target, name, directory=False):
        link = self.vault / name
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + type(exc).__name__)
        return link

class LinkTest(ReferenceCase):
    def setUp(self):
        super().setUp()
        self.seed('knowledge/concepts/Var Olan Not.md', '# Var olan not\n')
        self.seed('knowledge/concepts/ek.png', 'png')
        self.seed(COMPANION + '/Core.md', '# Kimlik\n')

    def dead(self):
        return [(entry['file'], entry['line'], entry['target']) for entry in references.check(self.vault)['dead']]

    def test_live_links_in_every_form_are_not_reported(self):
        self.seed('AGENTS.md', '\n'.join([
            '[[Var Olan Not]] [[var olan not|takma ad]] [[Var Olan Not#Başlık]] [[Var Olan Not\\|tablo]]',
            '[[knowledge/concepts/Var Olan Not]] ![[ek.png]] [[#yalnız başlık]]',
            '[not](knowledge/concepts/Var%20Olan%20Not.md) [not](<knowledge/concepts/Var Olan Not.md>)',
            '[kök](/knowledge/concepts/Var Olan Not.md#bolum) [dış](https://example.com/x.md) [posta](mailto:a@b.c)',
            '[çapa](#bolum) [dışarı](../baska-vault/not.md)', '']))
        self.assertEqual(self.dead(), [])

    def test_vault_root_links_fold_turkish_dotted_i_and_keep_root_and_dotless_i_strict(self):
        self.seed('İletişim/Not.md', '# İletişim\n')
        self.seed('Arşiv/alt/kira.md', '# Kira\n')
        self.seed('kir/not.md', '# Kir\n')
        self.seed('AGENTS.md', '\n'.join([
            '[İletişim](/iletişim/not.md) [[/iletişim/not]] [Klasör](/arşiv/alt)',
            '[Taşınan](/alt/kira.md) [Kır](/kır/not.md)', '']))
        self.assertEqual(self.dead(), [('AGENTS.md', 2, '/alt/kira.md'), ('AGENTS.md', 2, '/kır/not.md')])

    def test_dead_links_are_listed_with_file_line_and_target(self):
        self.seed('.obsidian/Gizli.md', '# a note in a hidden folder is no target\n')
        self.seed('AGENTS.md', '# Talimat\n\nÖnce [[Silinmiş Not]] oku.\n[rehber](docs/yok.md)\n[[Gizli]]\n')
        self.seed('.agents/skills/ornek/SKILL.md', '---\nname: ornek\n---\n\n[[knowledge/concepts/Taşınmış]]\n')
        self.seed(COMPANION + '/Kurallar.md', '# Kurallar\n- [[Eski Kural Notu]] geçerli.\n')
        self.assertEqual(sorted(self.dead()), [('.agents/skills/ornek/SKILL.md', 5, 'knowledge/concepts/Taşınmış'),
            ('AGENTS.md', 3, 'Silinmiş Not'), ('AGENTS.md', 4, 'docs/yok.md'), ('AGENTS.md', 5, 'Gizli'),
            (COMPANION + '/Kurallar.md', 2, 'Eski Kural Notu'),])

    def test_a_private_file_is_not_named_nor_its_link_targets(self):
        for header in ('visibility: private', 'tags: [gizli]', 'visibility: gizli'):
            for name in (COMPANION + '/Kurallar.md', '.agents/skills/ornek/SKILL.md'):
                self.seed(name, f'---\n{header}\n---\n[[Özel Dava]] [plan](yok.md)\n')
            self.seed('AGENTS.md', '[[Silinmiş Not]]\n')
            self.assertEqual(self.dead(), [('AGENTS.md', 1, 'Silinmiş Not')], header)

    def test_code_examples_and_placeholders_are_not_links(self):
        self.seed('.claude/skills/ornek/SKILL.md', '\n'.join(['```markdown', '[[Örnek Not]] ve [bağlantı](yok.md)', '```',
            'Satır içi `[[Kod Notu]]` sayılmaz.', '[[<not-adı>]] ve [x]({yol}) de sayılmaz.',
            '~~~', '[[Başka Örnek]]', '~~~', '[[Gerçek Kırık]]', '']))
        self.assertEqual(self.dead(), [('.claude/skills/ornek/SKILL.md', 9, 'Gerçek Kırık')])

    def test_code_in_callouts_and_list_items_is_not_a_link(self):
        self.seed('AGENTS.md', '\n'.join(['> [!example]', '> ```md', '> [[Kutudaki Örnek]]', '> ```', '',
            '- ```md', '  [[Maddedeki Örnek]]', '  ```', '', '\u2028[[Gerçek Kırık]]', '']))
        self.assertEqual(self.dead(), [('AGENTS.md', 10, 'Gerçek Kırık')])
        self.seed('AGENTS.md', '1. Kur:\n    ```bash\npip install x\n```\n\n[[Gerçek Kırık]]\n')
        self.assertEqual(self.dead(), [('AGENTS.md', 6, 'Gerçek Kırık')])

    def test_links_resolve_like_obsidian_on_every_file_system(self):
        self.seed(unicodedata.normalize('NFD', 'notlar/Kaşık Ğöz.md'), 'x')
        self.seed('Notlar2/v3.2 Plan.md', 'x')
        self.seed('ekler/Not (1).md', 'x')
        self.seed('.agents/skills/ornek/SKILL.md', '# skill\n')
        self.seed('.agents/skills/ornek/references/a.md', '[b](references/b.md)\n')
        self.seed('.agents/skills/ornek/references/b.md', 'x')
        self.seed('AGENTS.md', '\n'.join([
            '[[Kaşık Ğöz]] [[notlar/kaşık ğöz]] [[concepts/Var Olan Not]] [[notlar2/V3.2 PLAN]]',
            '[x](notlar2/v3.2%20plan) [x](ekler/Not%20(1).md) [x](concepts/Var%20Olan%20Not.md)',
            '<!-- beyin-v3:start -->', '<!-- [[Yorumdaki Not]] -->', '%% [[Obsidian Yorumu]] %%',
            '````markdown', '```', '[[İç İçe Örnek]]', '```', '````', '```', '[[Kapanmamış]]', '']))
        self.assertEqual(self.dead(), [])

    def test_each_dead_link_is_reported_once_and_bounded(self):
        for root in ('.agents', '.claude'):
            self.seed(root + '/skills/ornek/SKILL.md', '[[Kopyada Kırık]]\n')
        self.seed('AGENTS.md', '[[' + 'u' * 500 + ']]\n')
        self.assertEqual(sorted(self.dead()), [('.agents/skills/ornek/SKILL.md', 1, 'Kopyada Kırık'),
                                               ('AGENTS.md', 1, 'u' * 200)])

    def test_absolute_links_are_read_as_paths(self):
        live = self.vault / 'knowledge/concepts/Var Olan Not.md'
        missing = self.vault / 'knowledge/concepts/Silinmiş.md'
        outside = self.vault.parent / 'outside note.md'
        outside.write_bytes('# dışarıda\n'.encode('utf-8'))
        self.seed('AGENTS.md', '\n'.join(['[not](<%s>)' % live.as_posix(), '[yok](<%s>)' % missing.as_posix(),
            '[dış](<%s>)' % outside.as_posix(),
            '[[%s]] [[C:\\ornek\\Beyin\\notlar\\not]] [[C:/ornek/Beyin/notlar/not]]' % live.as_posix(),
            '[[\\\\sunucu\\paylasim\\Beyin\\not]] [w](C:\\ornek\\Beyin\\not.md) [w](C:/ornek/Beyin/not.md)', '']))
        self.assertEqual(self.dead(), [('AGENTS.md', 2, missing.as_posix())])
        # A leading slash is also a vault-root link: found nowhere it is reported, even if it names a file elsewhere.
        # A Windows path starts with a drive; use the leading-slash form on every host.
        nowhere = self.vault.parent / 'olmayan/not.md'
        target = '/' + nowhere.relative_to(nowhere.anchor).as_posix()
        self.seed('AGENTS.md', '[not](<%s>)\n' % target)
        self.assertEqual(self.dead(), [('AGENTS.md', 1, target)])

    def test_report_is_capped_and_says_so(self):
        self.seed('AGENTS.md', ''.join('[[Yok %d]]\n' % number for number in range(25)))
        report = references.check(self.vault)
        self.assertEqual((report['dead_count'], len(report['dead']), report['truncated']), (25, 20, True))

    def test_escaped_and_mismatched_backticks_do_not_hide_dead_links(self):
        self.seed('.claude/skills/ornek/SKILL.md', '\n'.join([r'\`[[Kacisli 1]]\`', r'\`metin [yok](docs/yok.md) `kod`',
            r'\\\`[[Kacisli 3]]\\\`', r'\\`[[Gercek Kod]]`', r'a ` b ``kod`` [yok2](docs/yok2.md) ``ek``',
            r'metin ```kapanmamis [yok3](docs/yok3.md) `kod`', r'`<!--` [[Yorum Disi]] `-->`',
            r'[r](<draft.md) ve kapanmamis ` [[Tek Kapanmamis]]', '',]))
        skill = '.claude/skills/ornek/SKILL.md'
        expected = [(1, 'Kacisli 1'), (2, 'docs/yok.md'), (3, 'Kacisli 3'), (5, 'docs/yok2.md'),
                    (6, 'docs/yok3.md'), (7, 'Yorum Disi'), (8, 'Tek Kapanmamis'), (8, 'draft.md')]
        self.assertEqual(self.dead(), [(skill, n, target) for n, target in expected])

    def test_backticks_in_comments_do_not_hide_links_after_comments(self):
        for text, line, target in ((r'<!-- [[Yorum İçi]] \` ` --> [[Yorum Dışı]] `', 1, 'Yorum Dışı'),
            ('%% [[Obsidian İçi]]\n' + r'\` ` %% [[Obsidian Dışı]] `', 2, 'Obsidian Dışı'),
            ('`<!--` <!-- [[Gerçek Yorum]] --> [[Son Bağlantı]]', 1, 'Son Bağlantı'),):
            with self.subTest(target=target):
                self.seed('AGENTS.md', text + '\n')
                self.assertEqual(self.dead(), [('AGENTS.md', line, target)])

    def test_fence_openers_inside_comments_are_literal(self):
        for opener, closer, fence in (('<!--', '-->', '```'), ('%%', '%%', '~~~')):
            with self.subTest(opener=opener):
                self.seed('AGENTS.md', '\n'.join([opener, fence + 'markdown', '[[Yorum İçi]]', closer, '[[Yorum Dışı]]',
                    fence, '[[Kod İçi]]', fence, '[[Kod Dışı]]', '',]))
                self.assertEqual(self.dead(), [('AGENTS.md', 5, 'Yorum Dışı'), ('AGENTS.md', 9, 'Kod Dışı')])

    def test_removing_a_comment_does_not_splice_a_link(self):
        self.seed('AGENTS.md', r'[örnek]<!-- \` ` -->(phantom.md) `' + '\n' r'[[Ön<!-- \` ` -->Ek]] `' + '\n'
                   '[etiket <!-- açıklama -->](real.md)\n')
        self.assertEqual(self.dead(), [('AGENTS.md', 3, 'real.md')])

    def test_markdown_links_allow_spaces_and_tabs_inside_parentheses(self):
        self.seed('AGENTS.md', '\n'.join([
            '[ilk](  docs/ilk.md)', '[son](docs/son.md  )',
            '[not](\t<docs/Kayıp Not.md#özet> "Oku"\t)', '![ek]( ekler/resim%20(1).png )', '']))
        self.assertEqual(self.dead(), [('AGENTS.md', 1, 'docs/ilk.md'), ('AGENTS.md', 2, 'docs/son.md'),
                                       ('AGENTS.md', 3, 'docs/Kayıp Not.md'), ('AGENTS.md', 4, 'ekler/resim (1).png')])

    def test_padded_links_keep_existing_target_rules(self):
        self.seed('AGENTS.md', '\n'.join([
            '[var]( <knowledge/concepts/Var Olan Not.md> )', '[dış]( https://example.com/x.md )',
            '[çapa]( #özet )', '[boş](   )', '[geçersiz]( docs/iki kelime.md )',
            "[yok]( docs/yok.md?v=1#özet 'Başlık'  ) [diğer](docs/diger.md)", '']))
        self.assertEqual(self.dead(), [('AGENTS.md', 6, 'docs/yok.md'), ('AGENTS.md', 6, 'docs/diger.md')])

    def test_encoded_fragments_and_queries_do_not_cut_filenames(self):
        for stem in ('C#', 'Issue #42', '100% #1', '#etiket', 'a'):
            self.seed(f'knowledge/{stem}.md')
        live = ['knowledge/C%23.md', 'knowledge/C%23', 'knowledge/C%23.md#kurulum', 'knowledge/C%23.md?v=1#kurulum',
                'knowledge/Issue%20%2342.md#ozet', 'knowledge/100%25%20%231.md', 'knowledge/%23etiket.md',
                '<knowledge/C%23.md#kurulum>', 'knowledge/a.md?v=1#bolum', '#bolum', '?v=1', '?v=1#bolum',
                'https://example.com/a%23b?q=1#f']
        if os.name != 'nt':
            self.seed('knowledge/neden?.md')
            live.extend(('knowledge/neden%3F.md?v=1#bolum', '<knowledge/neden%3F.md#bolum>'))
        dead = [('knowledge/C%23%20Yok.md#bolum', 'knowledge/C# Yok.md'), ('knowledge/%23silinmis.md', 'knowledge/#silinmis.md'),
                ('%23kok-yok.md', '#kok-yok.md'), ('knowledge/%3Fsoru.md', 'knowledge/?soru.md'),
                ('%3Fkok-soru.md', '?kok-soru.md'), ('knowledge/soru%3Fyok.md?v=1#bolum', 'knowledge/soru?yok.md'),
                ('<knowledge/C%23%20Kapanmamis.md#bolum', 'knowledge/C# Kapanmamis.md'),
                ('knowledge/bozuk%ZZ.md#bolum', 'knowledge/bozuk%ZZ.md'), ('knowledge/yuzde%.md?v=1#bolum', 'knowledge/yuzde%.md')]
        links = [url for url, _ in dead] + live
        self.seed('AGENTS.md', ''.join(f'[Not]({url})\n' for url in links))
        self.assertEqual(self.dead(), [('AGENTS.md', n, path) for n, (_, path) in enumerate(dead, 1)])

    def test_an_absolute_link_is_dead_when_its_note_moved_below_another_folder(self):
        self.seed('Arşiv/notlar/kira.md', 'x')
        old, new = '/notlar/kira.md', '/Arşiv/notlar/kira.md'
        self.seed('AGENTS.md', '\n'.join([f'[eski]({old})', f'[eski](<{(self.vault / old[1:]).as_posix()}>)', f'[yeni]({new})',
                                           f'[yeni]({new[:-3]})', '[[notlar/kira]]', '']))
        self.assertEqual(self.dead(), [('AGENTS.md', 1, old), ('AGENTS.md', 2, (self.vault / old[1:]).as_posix())])

    def test_turkish_dotted_i_links_resolve_while_dotless_i_stays_distinct(self):
        self.seed('notes/İstanbul.md', '# İstanbul\n')
        self.seed('notes/istanbul-alt.md', '# alt\n')
        self.seed('İşler/Rapor.md', '# Rapor\n')
        self.seed('notes/kir.md', '# Kir\n')
        self.seed('AGENTS.md', '\n'.join([
            '[[istanbul]] [plan](notes/istanbul.md) [[İstanbul-Alt]] [[işler/rapor]]',
            '[[kır]] [eksik](notes/kır.md) [[izmir]]', '']))
        self.assertEqual(self.dead(), [
            ('AGENTS.md', 2, 'kır'),
            ('AGENTS.md', 2, 'izmir'),
            ('AGENTS.md', 2, 'notes/kır.md'),
        ])

class DiscoveryTest(ReferenceCase):
    def found(self):
        return [path.relative_to(self.vault).as_posix() for path in references.instruction_files(self.vault)]

    def test_healthy_discovery_preserves_order_case_and_mirrors(self):
        self.seed('AGENTS.md')
        self.seed('CLAUDE.md', '# different instructions\n')
        self.seed(COMPANION + '/Kurallar.md')
        for root in ('.agents', '.claude', '.kiro'):
            self.seed(root + '/skills/demo/SKILL.md', '[[Missing]]\n')
        self.seed('.agents/skills/demo/.hidden/reference.md')
        self.seed('.agents/skills/demo/UPPER.MD')
        self.seed('.agents/skills/demo/no.txt')
        self.seed('.kiro/skills/demo/other.md')
        (self.vault / '.agents/skills/directory.md').mkdir()
        expected = ['AGENTS.md', 'CLAUDE.md', COMPANION + '/Kurallar.md',
                    '.agents/skills/demo/.hidden/reference.md', '.agents/skills/demo/SKILL.md']
        # pathlib's default glob case follows the platform, not Obsidian link matching.
        if Path('UPPER.MD').match('*.md'):
            expected.append('.agents/skills/demo/UPPER.MD')
        expected.append('.kiro/skills/demo/other.md')
        self.assertEqual(self.found(), expected)
        self.assertEqual(references.check(self.vault), {
            'checked_files': len(expected), 'dead_count': 1, 'truncated': False,
            'dead': [{'file': '.agents/skills/demo/SKILL.md', 'line': 1, 'target': 'Missing'}]})

    def test_root_and_file_symlinks_follow_but_nested_directory_symlinks_do_not(self):
        source = self.seed('AGENTS.md')
        self.symlink(source, 'CLAUDE.md')
        target = self.vault.parent / 'skill-source'
        target.mkdir()
        (target / 'SKILL.md').write_text('# skill\n', encoding='utf-8')
        self.symlink(target, '.agents/skills', directory=True)
        self.symlink(source, '.claude/skills/file.md')
        self.symlink(target, '.claude/skills/nested', directory=True)
        self.symlink(self.vault / 'missing', '.kiro/skills/dangling.md')
        alias = self.symlink(self.vault, '../vault-alias', directory=True)
        self.assertEqual(self.found(), ['AGENTS.md', '.agents/skills/SKILL.md'])
        self.assertEqual(references.check(alias), references.check(self.vault))
        self.assertNotIn('skill.md', references._note_index(self.vault))

    def test_note_index_keeps_hidden_files_prunes_hidden_folders_and_directory_symlinks(self):
        self.seed('visible/.hidden.md')
        self.seed('visible/.hidden-folder/Excluded.md')
        self.seed('visible/Case Note.MD')
        outside = self.vault.parent / 'external'
        outside.mkdir()
        (outside / 'ExcludedAlso.md').write_text('# outside\n', encoding='utf-8')
        self.symlink(outside, 'linked-directory', directory=True)
        index = references._note_index(self.vault)
        for key in ('.hidden.md', '.hidden', 'case note', 'visible/case note.md', 'linked-directory'):
            self.assertIn(key, index)
        for key in ('excluded', 'excludedalso', '.hidden-folder'):
            self.assertNotIn(key, index)

    def test_walk_does_not_descend_into_windows_directory_junctions(self):
        import stat
        import subprocess
        from types import SimpleNamespace

        junc_dir = self.vault / 'linked-junc'
        (junc_dir).mkdir()
        (junc_dir / 'ExcludedAlso.md').write_text('# outside\n', encoding='utf-8')
        cloud_dir = self.vault / 'cloud-dir'
        cloud_dir.mkdir()
        (cloud_dir / 'CloudNote.md').write_text('# cloud\n', encoding='utf-8')
        nested_skill = self.vault / '.claude' / 'skills' / 'nested-junc'
        nested_skill.mkdir(parents=True)
        (nested_skill / 'Skill.md').write_text('# skill\n', encoding='utf-8')

        real_scandir = os.scandir

        class EntryProxy:
            def __init__(self, entry, tag):
                self._entry = entry
                self._tag = tag
                self.name = entry.name
                self.path = entry.path

            def is_dir(self, *, follow_symlinks=True):
                return self._entry.is_dir(follow_symlinks=follow_symlinks)

            def is_symlink(self):
                return False

            def stat(self, *, follow_symlinks=True):
                if not follow_symlinks:
                    return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=self._tag)
                return self._entry.stat(follow_symlinks=follow_symlinks)

        class ScanProxy:
            def __init__(self, ctx):
                self._ctx = ctx

            def __enter__(self):
                items = []
                for entry in self._ctx.__enter__():
                    p = Path(entry.path)
                    if p in (junc_dir, nested_skill):
                        items.append(EntryProxy(entry, 0xA0000003))
                    elif p == cloud_dir:
                        items.append(EntryProxy(entry, 0x9000001A))
                    else:
                        items.append(entry)
                return iter(items)

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        with patch('beyin_v3_references.os.scandir', side_effect=lambda p: ScanProxy(real_scandir(p))):
            index = references._note_index(self.vault)
            self.assertNotIn('excludedalso', index)
            self.assertIn('cloudnote', index)
            self.assertNotIn('.claude/skills/nested-junc/Skill.md', self.found())

        if os.name == 'nt':
            for d in (junc_dir, nested_skill, cloud_dir):
                for child in list(d.iterdir()):
                    child.unlink()
                d.rmdir()
            outside = self.vault.parent / 'ext-junc'
            outside.mkdir()
            (outside / 'ExcludedAlso.md').write_text('# outside\n', encoding='utf-8')
            outside_skills = self.vault.parent / 'ext-skills'
            outside_skills.mkdir()
            (outside_skills / 'Skill.md').write_text('# skill\n', encoding='utf-8')
            linked = self.vault / 'linked-dir'
            skill_link = self.vault / '.claude' / 'skills' / 'nested-junc'
            loop_link = self.vault / 'loop-junc'
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(linked), str(outside)], check=True, capture_output=True)
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(skill_link), str(outside_skills)], check=True, capture_output=True)
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(loop_link), str(self.vault)], check=True, capture_output=True)
            self.addCleanup(lambda: linked.rmdir() if linked.exists() else None)
            self.addCleanup(lambda: skill_link.rmdir() if skill_link.exists() else None)
            self.addCleanup(lambda: loop_link.rmdir() if loop_link.exists() else None)
            self.assertNotIn('excludedalso', references._note_index(self.vault))
            self.assertNotIn('.claude/skills/nested-junc/Skill.md', self.found())
            self.assertEqual(references.check(self.vault)['dead'], [])

    def test_companion_selection_preserves_named_custom_ambiguous_and_ignored_folders(self):
        self.seed('custom/Soul.md')
        self.seed('custom/Kurallar.md')
        self.seed('archive/Core.md')
        self.seed('.hidden/Core.md')
        for expected in ('custom', 'My Echo', None):
            with self.subTest(expected=expected):
                if expected == 'My Echo':
                    self.seed('My Echo/Kurallar.md')
                elif expected is None:
                    self.seed('Other Companion/Kurallar.md')
                selected = companion.directory(self.vault)
                self.assertEqual(selected, self.vault / expected if expected else None)
                self.assertEqual(companion.directory(self.vault, strict=True), selected)
                files = references.instruction_files(self.vault)
                self.assertEqual(files, [selected / 'Kurallar.md'] if selected else [])

    def test_companion_directory_symlinks_are_ignored(self):
        self.seed('custom/Core.md')
        self.symlink(self.vault / 'custom', 'Linked Companion', directory=True)
        self.assertEqual(companion.directory(self.vault), self.vault / 'custom')
        self.assertEqual(companion.directory(self.vault, strict=True), self.vault / 'custom')

    def test_missing_optional_files_and_non_directory_skill_parents_are_normal(self):
        self.seed('.kiro', '# a file, not a client folder\n')
        self.assertEqual(references.check(self.vault), EMPTY)
        for strict in (False, True):
            self.assertEqual(companion.directory(self.vault, strict=strict), self.vault / COMPANION)

    def test_io_errors_are_not_silently_reported_as_missing(self):
        def failing(method, target, error):
            def call(path, *args, **kwargs):
                if Path(path) == target:
                    raise error
                return method(path, *args, **kwargs)
            return call

        self.seed('AGENTS.md', '[[Missing]]')
        self.seed('custom/Core.md')
        self.seed('.agents/skills/nested/SKILL.md')
        self.seed('notes/test.md')
        # Before 3.14 is_file and is_dir can still raise. Simulate the newer silent False.
        for name in ('AGENTS.md', '.agents/skills', 'custom/Core.md'):
            target = self.vault / name
            with (self.subTest(name), patch.object(Path, 'stat', failing(Path.stat, target, PermissionError())),
                  patch.object(Path, 'is_file', return_value=False), patch.object(Path, 'is_dir', return_value=False),
                  self.assertRaises(PermissionError)):
                references.check(self.vault)
        for name in ('.agents/skills', '.agents/skills/nested', 'notes'):
            with (self.subTest(name), patch('os.scandir', failing(os.scandir, self.vault / name, OSError(errno.EIO))),
                  self.assertRaises(OSError)):
                references.check(self.vault)

    def test_entry_classification_errors_propagate_instead_of_becoming_files(self):
        with patch.object(os, 'scandir') as scan:
            entry = Mock(path=str(self.vault / 'notes'), name='notes')
            entry.is_dir.side_effect = OSError(errno.EIO, 'private-entry-canary')
            scan.return_value.__enter__.return_value = iter([entry])
            self.assertRaises(OSError, references._note_index, self.vault)

    def test_companion_failure_is_not_silently_ignored(self):
        with patch.object(companion, 'directory', side_effect=OSError('private-companion-canary')):
            self.assertRaises(OSError, references.check, self.vault)

    def test_a_file_that_cannot_be_read_is_not_a_successful_partial_check(self):
        for name in ('.agents/skills/demo/SKILL.md', '.claude/skills/demo/SKILL.md'):
            self.seed(name)
        self.seed('AGENTS.md', '[[Missing note]]\n')
        failed = self.seed('CLAUDE.md', '[[Other missing note]]\n')
        alias = self.root / 'vault-alias'
        try:
            alias.symlink_to(self.vault, target_is_directory=True)
        except (OSError, NotImplementedError):
            alias = self.vault
        before = snapshot(self.vault)
        for vault, method, target in ((self.vault, 'read_bytes', self.vault / '.agents/skills/demo/SKILL.md'),
                                      (self.vault, 'read_text', failed), (alias, 'read_text', failed)):
            with self.subTest(vault=vault.name, file=target.name):
                original, refused = getattr(Path, method), []

                def read(path, *args, **kwargs):
                    if path.resolve() == target.resolve():
                        refused.append(path)
                        raise PermissionError('private-path-and-content-canary')
                    return original(path, *args, **kwargs)

                with patch.object(Path, method, read), self.assertRaises(PermissionError):
                    references.check(vault)
                self.assertEqual(len(refused), 1)
        self.assertEqual(snapshot(self.vault), before)

class InstalledDoctorTest(InstalledVault):  # #587, #995
    def doctor(self, *flags, **options):
        return self.output('doctor', *flags, **options)

    def links(self):
        return json.loads(self.doctor())['instruction_references']

    def assert_unavailable(self, error, changed=None):
        """`changed` are the managed files that the doctor cannot compare and that stop the next update (#995)."""
        report = json.loads(self.doctor('--json'))
        self.assertEqual(report['instruction_references'], {'status': 'unavailable', 'error': error})
        self.assertTrue({'state_location', 'preferences', 'jev'} <= report.keys())
        found = [row['path'] for row in report['katman']['degisen_yonetilen']]
        if changed is not None:
            self.assertEqual(found, changed)
        self.assertEqual(report['status'] == 'needs_attention', bool(found))
        human = self.doctor('--human')
        self.assertIn(error, human)
        self.assertNotIn('kırık bağlantı (bilgi)', human)
        self.assertNotIn('canary', human)

    def closed(self, path):
        mode = path.stat().st_mode
        path.chmod(0)
        self.addCleanup(path.chmod, mode)
        try:
            if path.is_dir():
                list(path.iterdir())
            else:
                path.read_bytes()
        except PermissionError:
            return lambda: path.chmod(mode)
        self.skipTest('current user bypasses permissions')

    def test_dead_links_and_an_invalid_file_are_reported_without_writes(self):
        source = self.vault / 'AGENTS.md'
        healthy = source.read_bytes()
        source.write_bytes(healthy + b'\n[[Missing note]]\n')
        before = snapshot(self.vault)
        result = json.loads(self.doctor('--json', process=True))
        report = result['instruction_references']
        self.assertEqual((report['dead_count'], report['dead'][0]['target']), (1, 'Missing note'))
        self.assertNotEqual(result['status'], 'needs_attention')
        text = self.doctor('--human')
        self.assertIn('Missing note', text)
        self.assertNotIn('denetimi tamamlanamadı', text)
        self.assertEqual(snapshot(self.vault), before)
        source.write_bytes(healthy + b'\n[[private-content-canary]]\n\xff')
        before = snapshot(self.vault)
        self.assert_unavailable('UnicodeDecodeError', ['AGENTS.md'])
        self.assertEqual(snapshot(self.vault), before)

    @unittest.skipIf(os.name == 'nt', 'POSIX read permissions required')
    def test_an_unreadable_instruction_file_is_reported(self):
        source = self.vault / 'AGENTS.md'
        original = source.read_bytes()
        reopen = self.closed(source)
        self.assert_unavailable('PermissionError', ['AGENTS.md'])
        reopen()
        self.assertEqual(source.read_bytes(), original)

    @unittest.skipIf(os.name == 'nt', 'POSIX directory permissions required')
    def test_an_unreadable_folder_never_gives_a_smaller_report(self):
        rules = COMPANION + '/Kurallar.md'
        for folder, files, dead in (('.agents/skills/canary', {'.agents/skills/canary/SKILL.md': '[[Missing]]\n'}, 1),
                ('.agents/skills', {'.agents/skills/canary.md': '[[Missing]]\n'}, 1),
                ('notes/canary', {'notes/canary/Existing.md': '# note\n', 'AGENTS.md': '[[Existing]]\n'}, 0),
                ('canary', {'canary/other.txt': 'maybe a companion folder\n', rules: '[[Missing]]\n'}, 1)):
            with self.subTest(folder=folder):
                self.doCleanups()
                self.setUp()  # a clean vault at the cached installation path
                for name, text in files.items():
                    self.seed(name, text)
                healthy, before = self.links(), snapshot(self.vault)
                self.assertEqual(healthy['dead_count'], dead)
                reopen = self.closed(self.vault / folder)
                self.assert_unavailable('PermissionError')
                reopen()
                self.assertEqual(snapshot(self.vault), before)
                self.assertEqual(self.links(), healthy)

    @unittest.skipIf(os.name == 'nt', 'POSIX directory permissions required')
    def test_unreadable_hidden_folder_remains_pruned(self):
        self.seed('.canary/Excluded.md', '# hidden\n')
        self.seed('AGENTS.md', '[[Excluded]]\n')
        healthy, before = self.links(), snapshot(self.vault)
        self.assertEqual(healthy['dead_count'], 1)
        reopen = self.closed(self.vault / '.canary')
        self.assertEqual(self.links(), healthy)
        text = self.doctor('--human')
        self.assertIn('Excluded', text)
        self.assertNotIn('denetimi tamamlanamadı', text)
        reopen()
        self.assertEqual(snapshot(self.vault), before)

class InstructionConflictTest(ReferenceCase):
    def test_old_compiler_rules_are_found_in_decomposed_turkish_letters(self):
        for name, sentence, conflicts in (('AGENTS.md', 'knowledge/ klasörünü derleyici yönetir.', 1),
                ('AGENTS.md', 'knowledge/ klasörünü derleyici günceller.', 1),
                ('AGENTS.md', 'knowledge/ notlarını elle düzenlemeyin.', 1),
                ('CLAUDE.md', 'knowledge/ notlarına dokunmadan önce oku.', 0)):
            with self.subTest(sentence=sentence):
                self.seed('AGENTS.md', '')
                self.seed(name, unicodedata.normalize('NFD', sentence) + '\n')
                found = [(row['file'], row['reason']) for row in projections.check_instruction_conflicts(self.vault)]
                self.assertEqual(found, [(name, 'legacy_v2_compiler_instruction')] * conflicts)

if __name__ == '__main__':
    unittest.main()
