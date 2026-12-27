"""Doctor lists in-vault links in instruction and skill files that point nowhere (#94, item 5).

Information only: no model call, no write, and the doctor status is not raised by it."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unicodedata
import unittest

from v3_package_helpers import inherited_env

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3_references as references  # noqa: E402

COMPANION = '🔮 850-Companion'


class ReferencesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-references-')
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name) / 'Örnek Beyin'
        self.write('knowledge/concepts/Var Olan Not.md', '# Var olan not\n')
        self.write('knowledge/concepts/ek.png', 'png')
        self.write(COMPANION + '/Core.md', '# Kimlik\n')

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        return path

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
        self.write('AGENTS.md', '# Talimat\n\nÖnce [[Silinmiş Not]] oku.\n[rehber](docs/yok.md)\n')
        self.write('.agents/skills/ornek/SKILL.md', '---\nname: ornek\n---\n\n[[knowledge/concepts/Taşınmış]]\n')
        self.write(COMPANION + '/Kurallar.md', '# Kurallar\n- [[Eski Kural Notu]] geçerli.\n')
        self.assertEqual(sorted(self.dead()), [
            ('.agents/skills/ornek/SKILL.md', 5, 'knowledge/concepts/Taşınmış'),
            ('AGENTS.md', 3, 'Silinmiş Not'),
            ('AGENTS.md', 4, 'docs/yok.md'),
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
        """An editor or an agent can paste a full path; that names one place instead of a vault link."""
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

    def test_an_absolute_link_is_dead_when_its_note_moved_below_another_folder(self):
        self.write('Arşiv/notlar/kira.md', 'x')
        old, new = '/notlar/kira.md', '/Arşiv/notlar/kira.md'
        self.write('AGENTS.md', '\n'.join([f'[eski]({old})', f'[eski](<{(self.vault / old[1:]).as_posix()}>)', f'[yeni]({new})',
                                           f'[yeni]({new[:-3]})', '[[notlar/kira]]', '']))
        self.assertEqual(self.dead(), [('AGENTS.md', 1, old), ('AGENTS.md', 2, (self.vault / old[1:]).as_posix())])

    def test_a_leading_slash_target_outside_the_vault_that_does_not_exist_is_still_dead(self):
        """A leading slash is also a vault-root link, so a target found nowhere stays dead.

        This is the documented limit: only the leading-slash spelling reaches here, and a path that
        names a file on another machine is reported rather than skipped."""
        missing = self.vault.parent / 'olmayan' / 'not.md'
        self.assertFalse(missing.exists())
        # A Windows native path starts with a drive, which has different semantics.
        # Exercise the documented leading-slash form on every host.
        target = '/' + missing.relative_to(missing.anchor).as_posix()
        self.assertTrue(target.startswith('/'))
        self.write('AGENTS.md', '[not](<%s>)\n' % target)
        self.assertEqual(self.dead(), [('AGENTS.md', 1, target)])

    def test_a_relative_link_that_resolves_to_nothing_is_still_dead(self):
        """Absolute paths are skipped only where they leave the vault; the vault check still works."""
        self.write('AGENTS.md', '[rehber](docs/yok.md)\n[[knowledge/concepts/Taşınmış Not]]\n')
        self.assertEqual(self.dead(), [('AGENTS.md', 1, 'docs/yok.md'),
                                       ('AGENTS.md', 2, 'knowledge/concepts/Taşınmış Not')])

    def test_hidden_folders_do_not_satisfy_a_bare_wikilink(self):
        self.write('.obsidian/Gizli.md', '# gizli\n')
        self.write('AGENTS.md', '[[Gizli]]\n')
        self.assertEqual(self.dead(), [('AGENTS.md', 1, 'Gizli')])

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


class DoctorIntegrationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-references-doctor-')
        self.addCleanup(tmp.cleanup)
        self.vault, self.state = Path(tmp.name) / 'Örnek Beyin', Path(tmp.name) / 'state'
        self.vault.mkdir()
        (self.vault / 'AGENTS.md').write_bytes('Bkz. [[Silinmiş Not]]\n'.encode('utf-8'))
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')

    def test_doctor_reports_dead_links_without_raising_status(self):
        before = sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*'))
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                                 '--state', str(self.state), 'doctor'], capture_output=True, text=True,
                                encoding='utf-8', env=self.env, cwd=self.vault, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        doctor = json.loads(result.stdout)
        self.assertEqual(doctor['instruction_references']['dead'],
                         [{'file': 'AGENTS.md', 'line': 1, 'target': 'Silinmiş Not'}])
        self.assertNotEqual(doctor['status'], 'needs_attention')
        self.assertEqual(sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*')), before)

    def test_human_output_names_the_first_links(self):
        spec = importlib.util.spec_from_file_location('references_entry', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        dead = [{'file': 'AGENTS.md', 'line': number, 'target': 'Yok %d' % number} for number in range(1, 6)]
        text = entry.human_result({'status': 'observed_metadata', 'instruction_references': {
            'checked_files': 1, 'dead_count': 5, 'dead': dead, 'truncated': False}}, 'doctor', '3.4.0')
        self.assertIn('Talimat ve beceri dosyalarında kırık bağlantı (bilgi): AGENTS.md:1 -> Yok 1, '
                      'AGENTS.md:2 -> Yok 2, AGENTS.md:3 -> Yok 3 ve 2 tane daha.', text)
        quiet = entry.human_result({'status': 'observed_metadata', 'instruction_references': {
            'checked_files': 1, 'dead_count': 0, 'dead': [], 'truncated': False}}, 'doctor', '3.4.0')
        self.assertNotIn('kırık bağlantı', quiet)


if __name__ == '__main__':
    unittest.main()
