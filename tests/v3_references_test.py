"""Doctor lists in-vault links in instruction and skill files that point nowhere (#94), and says so when it cannot look.

Information only: no model call, no write, and the doctor status is not raised by it."""
import errno
import importlib.util
import json
import os
from pathlib import Path
import sys
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import beyin_here, run_here
from v3_package_helpers import (ROOT, ScratchDirectory, inherited_env, install, isolated_env, run_python,
                                snapshot)

SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3_companion as companion  # noqa: E402
import beyin_v3_projections as projections  # noqa: E402
import beyin_v3_references as references  # noqa: E402

COMPANION = '🔮 850-Companion'
EMPTY = {'checked_files': 0, 'dead_count': 0, 'dead': [], 'truncated': False}


class VaultCase(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-references-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'Örnek Beyin', self.root / 'state'
        self.vault.mkdir()

    def write(self, name, text='# instructions\n'):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        return path

    def symlink(self, target, name, directory=False):
        link = self.vault / name
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + type(exc).__name__)
        return link


class LinkTest(VaultCase):
    """Which links of a file count, and which of them are dead."""

    def setUp(self):
        super().setUp()
        self.write('knowledge/concepts/Var Olan Not.md', '# Var olan not\n')
        self.write('knowledge/concepts/ek.png', 'png')
        self.write(COMPANION + '/Core.md', '# Kimlik\n')

    def dead(self):
        return [(entry['file'], entry['line'], entry['target']) for entry in references.check(self.vault)['dead']]

    def test_live_links_in_every_form_are_not_reported(self):
        self.write('AGENTS.md', '\n'.join([
            '[[Var Olan Not]] [[var olan not|takma ad]] [[Var Olan Not#Başlık]] [[Var Olan Not\\|tablo]]',
            '[[knowledge/concepts/Var Olan Not]] ![[ek.png]] [[#yalnız başlık]]',
            '[not](knowledge/concepts/Var%20Olan%20Not.md) [not](<knowledge/concepts/Var Olan Not.md>)',
            '[kök](/knowledge/concepts/Var Olan Not.md#bolum) [dış](https://example.com/x.md) [posta](mailto:a@b.c)',
            '[çapa](#bolum) [dışarı](../baska-vault/not.md)', '']))
        self.assertEqual(self.dead(), [])

    def test_dead_links_are_listed_with_file_line_and_target(self):
        self.write('.obsidian/Gizli.md', '# a note in a hidden folder is no target\n')
        self.write('AGENTS.md', '# Talimat\n\nÖnce [[Silinmiş Not]] oku.\n[rehber](docs/yok.md)\n[[Gizli]]\n')
        self.write('.agents/skills/ornek/SKILL.md', '---\nname: ornek\n---\n\n[[knowledge/concepts/Taşınmış]]\n')
        self.write(COMPANION + '/Kurallar.md', '# Kurallar\n- [[Eski Kural Notu]] geçerli.\n')
        self.assertEqual(sorted(self.dead()), [
            ('.agents/skills/ornek/SKILL.md', 5, 'knowledge/concepts/Taşınmış'),
            ('AGENTS.md', 3, 'Silinmiş Not'),
            ('AGENTS.md', 4, 'docs/yok.md'),
            ('AGENTS.md', 5, 'Gizli'),
            (COMPANION + '/Kurallar.md', 2, 'Eski Kural Notu'),
        ])

    def test_code_examples_and_placeholders_are_not_links(self):
        self.write('.claude/skills/ornek/SKILL.md', '\n'.join([
            '```markdown', '[[Örnek Not]] ve [bağlantı](yok.md)', '```',
            'Satır içi `[[Kod Notu]]` sayılmaz.', '[[<not-adı>]] ve [x]({yol}) de sayılmaz.',
            '~~~', '[[Başka Örnek]]', '~~~', '[[Gerçek Kırık]]', '']))
        self.assertEqual(self.dead(), [('.claude/skills/ornek/SKILL.md', 9, 'Gerçek Kırık')])

    def test_code_in_callouts_and_list_items_is_not_a_link(self):
        self.write('AGENTS.md', '\n'.join([
            '> [!example]', '> ```md', '> [[Kutudaki Örnek]]', '> ```', '',
            '- ```md', '  [[Maddedeki Örnek]]', '  ```', '', '\u2028[[Gerçek Kırık]]', '']))
        self.assertEqual(self.dead(), [('AGENTS.md', 10, 'Gerçek Kırık')])
        self.write('AGENTS.md', '1. Kur:\n    ```bash\npip install x\n```\n\n[[Gerçek Kırık]]\n')
        self.assertEqual(self.dead(), [('AGENTS.md', 6, 'Gerçek Kırık')])

    def test_links_resolve_like_obsidian_on_every_file_system(self):
        self.write(unicodedata.normalize('NFD', 'notlar/Kaşık Ğöz.md'), 'x')
        self.write('Notlar2/v3.2 Plan.md', 'x')
        self.write('ekler/Not (1).md', 'x')
        self.write('.agents/skills/ornek/SKILL.md', '# skill\n')
        self.write('.agents/skills/ornek/references/a.md', '[b](references/b.md)\n')
        self.write('.agents/skills/ornek/references/b.md', 'x')
        self.write('AGENTS.md', '\n'.join([
            '[[Kaşık Ğöz]] [[notlar/kaşık ğöz]] [[concepts/Var Olan Not]] [[notlar2/V3.2 PLAN]]',
            '[x](notlar2/v3.2%20plan) [x](ekler/Not%20(1).md) [x](concepts/Var%20Olan%20Not.md)',
            '<!-- beyin-v3:start -->', '<!-- [[Yorumdaki Not]] -->', '%% [[Obsidian Yorumu]] %%',
            '````markdown', '```', '[[İç İçe Örnek]]', '```', '````', '```', '[[Kapanmamış]]', '']))
        self.assertEqual(self.dead(), [])

    def test_each_dead_link_is_reported_once_and_bounded(self):
        for root in ('.agents', '.claude'):
            self.write(root + '/skills/ornek/SKILL.md', '[[Kopyada Kırık]]\n')
        self.write('AGENTS.md', '[[' + 'u' * 500 + ']]\n')
        self.assertEqual(sorted(self.dead()), [('.agents/skills/ornek/SKILL.md', 1, 'Kopyada Kırık'),
                                               ('AGENTS.md', 1, 'u' * 200)])

    def test_absolute_links_are_read_as_paths(self):
        live = self.vault / 'knowledge/concepts/Var Olan Not.md'
        missing = self.vault / 'knowledge/concepts/Silinmiş.md'
        outside = self.vault.parent / 'outside note.md'
        outside.write_bytes('# dışarıda\n'.encode('utf-8'))
        self.write('AGENTS.md', '\n'.join([
            '[not](<%s>)' % live.as_posix(),
            '[yok](<%s>)' % missing.as_posix(),
            '[dış](<%s>)' % outside.as_posix(),
            '[[%s]] [[C:\\ornek\\Beyin\\notlar\\not]] [[C:/ornek/Beyin/notlar/not]]' % live.as_posix(),
            '[[\\\\sunucu\\paylasim\\Beyin\\not]] [w](C:\\ornek\\Beyin\\not.md) [w](C:/ornek/Beyin/not.md)',
            '']))
        self.assertEqual(self.dead(), [('AGENTS.md', 2, missing.as_posix())])
        # A leading slash is also a vault-root link: found nowhere it is reported, even if it names a file elsewhere.
        # A Windows path starts with a drive; use the leading-slash form on every host.
        nowhere = self.vault.parent / 'olmayan/not.md'
        target = '/' + nowhere.relative_to(nowhere.anchor).as_posix()
        self.write('AGENTS.md', '[not](<%s>)\n' % target)
        self.assertEqual(self.dead(), [('AGENTS.md', 1, target)])

    def test_report_is_capped_and_says_so(self):
        self.write('AGENTS.md', ''.join('[[Yok %d]]\n' % number for number in range(25)))
        report = references.check(self.vault)
        self.assertEqual((report['dead_count'], len(report['dead']), report['truncated']), (25, 20, True))

    def test_escaped_and_mismatched_backticks_do_not_hide_dead_links(self):
        self.write('.claude/skills/ornek/SKILL.md', '\n'.join([
            r'\`[[Kacisli 1]]\`',
            r'\`metin [yok](docs/yok.md) `kod`',
            r'\\\`[[Kacisli 3]]\\\`',
            r'\\`[[Gercek Kod]]`',
            r'a ` b ``kod`` [yok2](docs/yok2.md) ``ek``',
            r'metin ```kapanmamis [yok3](docs/yok3.md) `kod`',
            r'`<!--` [[Yorum Disi]] `-->`',
            r'[r](<draft.md) ve kapanmamis ` [[Tek Kapanmamis]]',
            '',
        ]))
        self.assertEqual(self.dead(), [
            ('.claude/skills/ornek/SKILL.md', 1, 'Kacisli 1'),
            ('.claude/skills/ornek/SKILL.md', 2, 'docs/yok.md'),
            ('.claude/skills/ornek/SKILL.md', 3, 'Kacisli 3'),
            ('.claude/skills/ornek/SKILL.md', 5, 'docs/yok2.md'),
            ('.claude/skills/ornek/SKILL.md', 6, 'docs/yok3.md'),
            ('.claude/skills/ornek/SKILL.md', 7, 'Yorum Disi'),
            ('.claude/skills/ornek/SKILL.md', 8, 'Tek Kapanmamis'),
            ('.claude/skills/ornek/SKILL.md', 8, 'draft.md'),
        ])

    def test_backticks_in_comments_do_not_hide_links_after_comments(self):
        for text, line, target in (
            (r'<!-- [[Yorum İçi]] \` ` --> [[Yorum Dışı]] `', 1, 'Yorum Dışı'),
            ('%% [[Obsidian İçi]]\n' + r'\` ` %% [[Obsidian Dışı]] `', 2, 'Obsidian Dışı'),
            ('`<!--` <!-- [[Gerçek Yorum]] --> [[Son Bağlantı]]', 1, 'Son Bağlantı'),
        ):
            with self.subTest(target=target):
                self.write('AGENTS.md', text + '\n')
                self.assertEqual(self.dead(), [('AGENTS.md', line, target)])

    def test_fence_openers_inside_comments_are_literal(self):
        for opener, closer, fence in (('<!--', '-->', '```'), ('%%', '%%', '~~~')):
            with self.subTest(opener=opener):
                self.write('AGENTS.md', '\n'.join([
                    opener, fence + 'markdown', '[[Yorum İçi]]', closer, '[[Yorum Dışı]]',
                    fence, '[[Kod İçi]]', fence, '[[Kod Dışı]]', '',
                ]))
                self.assertEqual(self.dead(), [('AGENTS.md', 5, 'Yorum Dışı'), ('AGENTS.md', 9, 'Kod Dışı')])

    def test_removing_a_comment_does_not_splice_a_link(self):
        self.write('AGENTS.md', r'[örnek]<!-- \` ` -->(phantom.md) `' + '\n'
                   r'[[Ön<!-- \` ` -->Ek]] `' + '\n'
                   '[etiket <!-- açıklama -->](real.md)\n')
        self.assertEqual(self.dead(), [('AGENTS.md', 3, 'real.md')])

    def test_percent_encoded_fragment_and_query_characters_in_markdown_links(self):
        self.write('knowledge/C#.md', '# C#\n')
        self.write('knowledge/Issue #42.md', '# Issue 42\n')
        self.write('knowledge/100% #1.md', '# Yüzde\n')
        self.write('knowledge/#etiket.md', '# Etiket\n')
        self.write('knowledge/a.md', '# A\n')
        live_lines = [
            '[C#](knowledge/C%23.md)',
            '[C# uzantisiz](knowledge/C%23)',
            '[C# baslik](knowledge/C%23.md#kurulum)',
            '[C# sorgu](knowledge/C%23.md?v=1#kurulum)',
            '[Issue](knowledge/Issue%20%2342.md#ozet)',
            '[Yuzde](knowledge/100%25%20%231.md)',
            '[Etiket](knowledge/%23etiket.md)',
            '[Aci](<knowledge/C%23.md#kurulum>)',
            '[Normal](knowledge/a.md?v=1#bolum)',
            '[Capa](#bolum) [Sorgu](?v=1) [SorguCapa](?v=1#bolum) [Dis](https://example.com/a%23b?q=1#f)',
        ]
        if os.name != 'nt':
            self.write('knowledge/neden?.md', '# Neden\n')
            live_lines.extend([
                '[Soru](knowledge/neden%3F.md?v=1#bolum)',
                '[SoruAci](<knowledge/neden%3F.md#bolum>)',
            ])
        self.write('AGENTS.md', '\n'.join(live_lines) + '\n')
        self.assertEqual(self.dead(), [])

        self.write('AGENTS.md', '\n'.join([
            '[Yok 1](knowledge/C%23%20Yok.md#bolum)',
            '[Yok 2](knowledge/%23silinmis.md)',
            '[Yok 3](%23kok-yok.md)',
            '[Yok 4](knowledge/%3Fsoru.md)',
            '[Yok 5](%3Fkok-soru.md)',
            '[Yok 6](knowledge/soru%3Fyok.md?v=1#bolum)',
            '[Kapanmamis](<knowledge/C%23%20Kapanmamis.md#bolum)',
            '[Bozuk](knowledge/bozuk%ZZ.md#bolum)',
            '[EksikYuzde](knowledge/yuzde%.md?v=1#bolum)',
            '',
        ]))
        self.assertEqual(self.dead(), [
            ('AGENTS.md', 1, 'knowledge/C# Yok.md'),
            ('AGENTS.md', 2, 'knowledge/#silinmis.md'),
            ('AGENTS.md', 3, '#kok-yok.md'),
            ('AGENTS.md', 4, 'knowledge/?soru.md'),
            ('AGENTS.md', 5, '?kok-soru.md'),
            ('AGENTS.md', 6, 'knowledge/soru?yok.md'),
            ('AGENTS.md', 7, 'knowledge/C# Kapanmamis.md'),
            ('AGENTS.md', 8, 'knowledge/bozuk%ZZ.md'),
            ('AGENTS.md', 9, 'knowledge/yuzde%.md'),
        ])


class DiscoveryTest(VaultCase):
    """Which files are read; a folder or file that cannot be read is no complete report."""

    def found(self):
        return [path.relative_to(self.vault).as_posix() for path in references.instruction_files(self.vault)]

    def test_healthy_discovery_preserves_order_case_and_mirrors(self):
        self.write('AGENTS.md')
        self.write('CLAUDE.md', '# different instructions\n')
        self.write(COMPANION + '/Kurallar.md')
        for root in ('.agents', '.claude', '.kiro'):
            self.write(root + '/skills/demo/SKILL.md', '[[Missing]]\n')
        self.write('.agents/skills/demo/.hidden/reference.md')
        self.write('.agents/skills/demo/UPPER.MD')
        self.write('.agents/skills/demo/no.txt')
        self.write('.kiro/skills/demo/other.md')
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
        source = self.write('AGENTS.md')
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
        self.write('visible/.hidden.md')
        self.write('visible/.hidden-folder/Excluded.md')
        self.write('visible/Case Note.MD')
        outside = self.vault.parent / 'external'
        outside.mkdir()
        (outside / 'ExcludedAlso.md').write_text('# outside\n', encoding='utf-8')
        self.symlink(outside, 'linked-directory', directory=True)
        index = references._note_index(self.vault)
        for key in ('.hidden.md', '.hidden', 'case note', 'visible/case note.md', 'linked-directory'):
            self.assertIn(key, index)
        for key in ('excluded', 'excludedalso', '.hidden-folder'):
            self.assertNotIn(key, index)

    def test_index_is_lazy_and_built_only_once(self):
        self.write('AGENTS.md')
        with patch.object(references, '_note_index', side_effect=AssertionError('eager index')):
            self.assertEqual(references.check(self.vault)['dead_count'], 0)
        self.write('AGENTS.md', '[[One]] [[Two]]\n')
        with patch.object(references, '_note_index', wraps=references._note_index) as index:
            self.assertEqual(references.check(self.vault)['dead_count'], 2)
        index.assert_called_once_with(self.vault)

    def test_companion_selection_preserves_named_custom_ambiguous_and_ignored_folders(self):
        self.write('custom/Soul.md')
        self.write('custom/Kurallar.md')
        self.write('archive/Core.md')
        self.write('.hidden/Core.md')
        for expected in ('custom', 'My Echo', None):
            with self.subTest(expected=expected):
                if expected == 'My Echo':
                    self.write('My Echo/Kurallar.md')
                elif expected is None:
                    self.write('Other Companion/Kurallar.md')
                selected = companion.directory(self.vault)
                self.assertEqual(selected, self.vault / expected if expected else None)
                self.assertEqual(companion.directory(self.vault, strict=True), selected)
                files = references.instruction_files(self.vault)
                self.assertEqual(files, [selected / 'Kurallar.md'] if selected else [])

    def test_companion_directory_symlinks_are_ignored(self):
        self.write('custom/Core.md')
        self.symlink(self.vault / 'custom', 'Linked Companion', directory=True)
        self.assertEqual(companion.directory(self.vault), self.vault / 'custom')
        self.assertEqual(companion.directory(self.vault, strict=True), self.vault / 'custom')

    def test_missing_optional_files_and_non_directory_skill_parents_are_normal(self):
        self.write('.kiro', '# a file, not a client folder\n')
        self.assertEqual(references.check(self.vault), EMPTY)
        for strict in (False, True):
            self.assertEqual(companion.directory(self.vault, strict=strict), self.vault / COMPANION)

    def test_default_companion_predicate_behavior_is_unchanged(self):
        self.write('custom/Core.md')
        original = Path.is_file

        def fail(path):
            if path == self.vault / 'custom/Core.md':
                raise PermissionError('private-default-canary')
            return original(path)

        with patch.object(Path, 'is_file', fail):
            with self.assertRaises(PermissionError):
                companion.directory(self.vault)
        with patch.object(Path, 'is_file', return_value=False):
            self.assertEqual(companion.directory(self.vault), self.vault / companion.DEFAULT_DIRECTORY)
            self.assertEqual(companion.directory(self.vault, strict=True), self.vault / 'custom')

    def test_stat_errors_are_not_missing_files_even_with_suppressing_pathlib_predicates(self):
        for name in ('AGENTS.md', '.agents/skills', 'custom/Core.md'):
            with self.subTest(path=name):
                if name == '.agents/skills':
                    (self.vault / name).mkdir(parents=True, exist_ok=True)
                else:
                    self.write(name)
                target = self.vault / name
                original_stat, original_file, original_dir = Path.stat, Path.is_file, Path.is_dir

                def stat(path, *args, **kwargs):
                    if path == target:
                        raise PermissionError(errno.EACCES, 'private-stat-canary', str(path))
                    return original_stat(path, *args, **kwargs)

                def suppress(predicate):
                    def call(path, *args, **kwargs):
                        try:
                            return predicate(path, *args, **kwargs)
                        except OSError:
                            return False
                    return call

                # Python 3.14's predicates suppress all OSError. Exercise that boundary
                # on older interpreters too, while stat continues to surface the error.
                with patch.object(Path, 'stat', stat), \
                        patch.object(Path, 'is_file', suppress(original_file)), \
                        patch.object(Path, 'is_dir', suppress(original_dir)):
                    with self.assertRaises(PermissionError):
                        references.check(self.vault)

    def test_skill_and_note_scandir_failures_propagate(self):
        for name, operation in (('.agents/skills', references.instruction_files),
                                ('.agents/skills/nested', references.instruction_files),
                                ('notes', references._note_index)):
            with self.subTest(path=name):
                folder = self.vault / name
                folder.mkdir(parents=True, exist_ok=True)
                original = os.scandir

                def scan(path):
                    if Path(path) == folder:
                        raise OSError(errno.EIO, 'private-scan-canary', str(path))
                    return original(path)

                with patch.object(os, 'scandir', scan):
                    with self.assertRaises(OSError):
                        operation(self.vault)

    def test_entry_classification_errors_propagate_instead_of_becoming_files(self):
        folder = self.vault / 'notes'
        folder.mkdir()
        original = os.scandir

        class Entry:
            def __init__(self, entry):
                self.entry = entry

            def __getattr__(self, key):
                return getattr(self.entry, key)

            def is_dir(self, *args, **kwargs):
                if Path(self.entry.path) == folder:
                    raise OSError(errno.EIO, 'private-entry-canary')
                return self.entry.is_dir(*args, **kwargs)

        class Entries:
            def __init__(self, path):
                self.iterator = original(path)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.iterator.close()

            def __iter__(self):
                return self

            def __next__(self):
                return Entry(next(self.iterator))

        with patch.object(os, 'scandir', Entries):
            with self.assertRaises(OSError):
                references._note_index(self.vault)

    def test_companion_failure_is_not_silently_ignored(self):
        with patch.object(companion, 'directory', side_effect=OSError('private-companion-canary')):
            with self.assertRaises(OSError):
                references.check(self.vault)

    def test_a_file_that_cannot_be_read_is_not_a_successful_partial_check(self):
        for name in ('.agents/skills/demo/SKILL.md', '.claude/skills/demo/SKILL.md'):
            self.write(name)
        self.write('AGENTS.md', '[[Missing note]]\n')
        failed = self.write('CLAUDE.md', '[[Other missing note]]\n')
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

    def test_invalid_utf8_is_not_counted_as_checked(self):
        original = b'# Instructions\n[[Missing note]]\n\xff'
        source = self.vault / 'AGENTS.md'
        source.write_bytes(original)
        with self.assertRaises(UnicodeDecodeError):
            references.check(self.vault)
        self.assertEqual(source.read_bytes(), original)
        source.write_bytes(original[:-1])
        self.assertEqual(references.check(self.vault), {
            'checked_files': 1, 'dead_count': 1, 'dead': [
                {'file': 'AGENTS.md', 'line': 2, 'target': 'Missing note'}], 'truncated': False})


class DoctorTest(VaultCase):
    """What the doctor command and its text for people say about the check."""

    def test_doctor_reports_dead_links_without_raising_status(self):
        self.write('AGENTS.md', 'Bkz. [[Silinmiş Not]]\n')
        before = snapshot(self.vault)
        result = run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, 'doctor'],
                          self.vault, inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1'))
        self.assertEqual(result.returncode, 0, result.stderr)
        doctor = json.loads(result.stdout)
        self.assertEqual(doctor['instruction_references']['dead'],
                         [{'file': 'AGENTS.md', 'line': 1, 'target': 'Silinmiş Not'}])
        self.assertNotEqual(doctor['status'], 'needs_attention')
        self.assertEqual(snapshot(self.vault), before)

    def test_human_output_names_the_first_links_or_the_failed_check(self):
        spec = importlib.util.spec_from_file_location('references_entry', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)

        def human(report):
            return entry.human_result({'status': 'observed_metadata', 'instruction_references': report}, 'doctor',
                                      '3.4.0')
        dead = [{'file': 'AGENTS.md', 'line': number, 'target': 'Yok %d' % number} for number in range(1, 6)]
        self.assertIn('Talimat ve beceri dosyalarında kırık bağlantı (bilgi): AGENTS.md:1 -> Yok 1, '
                      'AGENTS.md:2 -> Yok 2, AGENTS.md:3 -> Yok 3 ve 2 tane daha.',
                      human(dict(EMPTY, checked_files=1, dead_count=5, dead=dead)))
        self.assertNotIn('kırık bağlantı', human(dict(EMPTY, checked_files=1)))
        failed = human({'status': 'unavailable', 'error': 'OSError', 'message': 'private-path-and-content-canary'})
        self.assertIn('Talimat ve beceri bağlantı denetimi tamamlanamadı (bilgi): OSError.', failed)
        self.assertNotIn('private-path-and-content-canary', failed)
        self.assertNotIn('kırık bağlantı (bilgi)', failed)


class InstalledDoctorTest(VaultCase):
    def setUp(self):
        super().setUp()
        self.env = isolated_env(self.root / 'home')
        self.env.update(XDG_STATE_HOME=str(self.root / 'xdg'), XDG_CONFIG_HOME=str(self.root / 'config'))
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def doctor(self, *flags, process=False):
        if process:
            result = run_python(self.vault / 'beyin.py', ['doctor', *flags], self.vault, self.env)
        else:
            result = beyin_here(self.vault, self.env, 'doctor', *flags)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b'')
        return result.stdout.decode('utf-8')

    def links(self):
        return json.loads(self.doctor())['instruction_references']

    def assert_unavailable(self, error, changed=None):
        """`changed` are the managed files that the doctor cannot compare and that stop the next update (#995)."""
        for flags in ((), ('--json',)):
            with self.subTest(flags=flags):
                report = json.loads(self.doctor(*flags))
                self.assertEqual(report['instruction_references'], {'status': 'unavailable', 'error': error})
                for key in ('state_location', 'preferences', 'jev'):
                    self.assertIn(key, report)
                found = [row['path'] for row in report['katman']['degisen_yonetilen']]
                if changed is not None:
                    self.assertEqual(found, changed)
                # The failed check itself is information only.
                self.assertEqual(report['status'] == 'needs_attention', bool(found))
        human = self.doctor('--human')
        self.assertIn('Talimat ve beceri bağlantı denetimi tamamlanamadı (bilgi): ' + error + '.', human)
        self.assertNotIn('kırık bağlantı (bilgi)', human)
        self.assertNotIn('canary', human)

    def closed(self, path):
        """Take every permission from a file or folder; the test is skipped where the user keeps them (root)."""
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
        self.assertNotIn('denetimi tamamlanamadı', self.doctor('--human'))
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
        for folder, files, dead in (
                ('.agents/skills/canary', {'.agents/skills/canary/SKILL.md': '[[Missing]]\n'}, 1),
                ('.agents/skills', {'.agents/skills/canary.md': '[[Missing]]\n'}, 1),
                ('notes/canary', {'notes/canary/Existing.md': '# note\n', 'AGENTS.md': '[[Existing]]\n'}, 0),
                ('canary', {'canary/other.txt': 'maybe a companion folder\n', rules: '[[Missing]]\n'}, 1)):
            with self.subTest(folder=folder):
                self.setUp()  # a fresh installation
                for name, text in files.items():
                    self.write(name, text)
                healthy, before = self.links(), snapshot(self.vault)
                self.assertEqual(healthy['dead_count'], dead)
                reopen = self.closed(self.vault / folder)
                self.assert_unavailable('PermissionError')
                reopen()
                self.assertEqual(snapshot(self.vault), before)
                self.assertEqual(self.links(), healthy)

    @unittest.skipIf(os.name == 'nt', 'POSIX directory permissions required')
    def test_unreadable_hidden_folder_remains_pruned(self):
        self.write('.canary/Excluded.md', '# hidden\n')
        self.write('AGENTS.md', '[[Excluded]]\n')
        healthy, before = self.links(), snapshot(self.vault)
        self.assertEqual(healthy['dead_count'], 1)
        reopen = self.closed(self.vault / '.canary')
        self.assertEqual(self.links(), healthy)
        self.assertNotIn('denetimi tamamlanamadı', self.doctor('--human'))
        reopen()
        self.assertEqual(snapshot(self.vault), before)


class InstructionConflictTest(VaultCase):
    def test_old_compiler_rules_are_found_in_decomposed_turkish_letters(self):
        for name, sentence, conflicts in (
                ('AGENTS.md', 'knowledge/ klasörünü derleyici yönetir.', 1),
                ('AGENTS.md', 'knowledge/ klasörünü derleyici günceller.', 1),
                ('AGENTS.md', 'knowledge/ notlarını elle düzenlemeyin.', 1),
                ('CLAUDE.md', 'knowledge/ notlarına dokunmadan önce oku.', 0)):
            with self.subTest(sentence=sentence):
                self.write('AGENTS.md', '')
                self.write(name, unicodedata.normalize('NFD', sentence) + '\n')
                found = [(row['file'], row['reason']) for row in projections.check_instruction_conflicts(self.vault)]
                self.assertEqual(found, [(name, 'legacy_v2_compiler_instruction')] * conflicts)


if __name__ == '__main__':
    unittest.main()
