"""`moc`: the generated map of a folder keeps the user's own text and lists only what its readers may see."""
import json
import os
from pathlib import Path
import plistlib
import sys
import time
import unittest
from unittest.mock import patch

from v3_knowledge_lint_test import LintVault, ROOT, cli, linter
import beyin_v3 as runtime
from beyin_v3_index import turkish_order
import beyin_v3_note_metadata
from beyin_v3_sync import SyncEngine
from v3_package_helpers import inherited_env, run_python

START, END = linter.MOC_START_MARKER, linter.MOC_END_MARKER
POSIX_ONLY = 'Windows file names cannot hold <, >, | or a newline'
OPEN_FILE = 'Windows cannot rename over an open file; only the pre-rename check applies'


class MocVault(LintVault):
    def setUp(self):
        super().setUp()
        self.target = self.vault / 'knowledge/MOC.md'
        self.target.parent.mkdir()

    def moc(self, folder='knowledge', name='MOC.md'):
        """The text of the map after one run."""
        self.result = linter.generate_moc(self.vault, folder, name)
        return (self.vault / folder / name).read_text(encoding='utf-8')


class OwnTextTest(MocVault):
    def setUp(self):
        super().setUp()
        self.write({'knowledge/a.md': '# A', 'knowledge/MOC.md': f'Handwritten text\n{START}\nold\n{END}\n'})

    def assert_refused(self, reason):
        with self.assertRaisesRegex(ValueError, reason):
            linter.generate_moc(self.vault)
        self.assertEqual([p.name for p in self.target.parent.iterdir() if p.name.startswith('.beyin')], [])

    def test_a_concurrent_edit_after_the_snapshot_is_refused(self):
        # Obsidian does not take the vault lock: it saves after the snapshot, while the
        # replacement is being prepared. The last check before the rename must see it.
        original_urandom = os.urandom  # the temporary file's name: asked for after the snapshot

        def editor_saves(*args, **kwargs):
            with open(self.target, 'a', encoding='utf-8') as handle:
                handle.write('Concurrent user text\n')
            return original_urandom(*args, **kwargs)

        with patch.object(os, 'urandom', editor_saves):
            self.assert_refused('changed')
        text = self.target.read_text(encoding='utf-8')
        self.assertIn('Concurrent user text', text)
        self.assertIn('\nold\n', text)

    @unittest.skipIf(os.name == 'nt', OPEN_FILE)
    def test_a_save_inside_the_replace_window_is_restored(self):
        original_replace = os.replace

        def editor_saves_then_rename(source, destination, *args, **kwargs):
            if Path(destination).resolve() == self.target.resolve():
                with open(self.target, 'a', encoding='utf-8') as handle:
                    handle.write('Window edit\n')
            return original_replace(source, destination, *args, **kwargs)

        with patch.object(os, 'replace', editor_saves_then_rename):
            self.assert_refused('restored')
        self.assertIn('Window edit', self.target.read_text(encoding='utf-8'))

    @unittest.skipIf(os.name == 'nt', OPEN_FILE)
    def test_a_truncating_save_is_waited_for_before_restoring(self):
        # The editor truncated the file inside the replace window and writes a moment later:
        # restoring the empty read would blank the user's note.
        saved = f'Handwritten text\n{START}\nold\n{END}\nKaydedilen yeni satır\n'.encode('utf-8')
        original_replace, editor = os.replace, {}

        def editor_truncates_then_rename(source, destination, *args, **kwargs):
            if Path(destination).resolve() == self.target.resolve() and not editor:
                editor['handle'] = open(self.target, 'r+b')
                editor['handle'].truncate(0)
            return original_replace(source, destination, *args, **kwargs)

        def editor_finishes_write(seconds):
            handle = editor.get('handle')
            if handle is not None and not handle.closed:
                handle.write(saved)
                handle.close()

        with patch.object(os, 'replace', editor_truncates_then_rename), \
                patch.object(time, 'sleep', editor_finishes_write):
            self.assert_refused('restored')
        self.assertEqual(self.target.read_bytes(), saved)

    @unittest.skipIf(os.name == 'nt', 'POSIX extended attributes')
    def test_an_update_keeps_finder_tags(self):
        values = {b'user.xdg.tags': b'Beyin'}
        if sys.platform == 'darwin':
            values |= {b'com.apple.TextEncoding': b'utf-8;134217984',
                       b'com.apple.metadata:_kMDItemUserTags': plistlib.dumps(['Beyin\n6'], fmt=plistlib.FMT_BINARY)}
        api = beyin_v3_note_metadata._metadata_api()
        with open(self.target, 'r+b') as handle:
            try:
                for name, value in values.items():
                    api.set(handle.fileno(), name, value)
            except OSError:
                self.skipTest('this file system keeps no extended attributes')
        self.assertEqual(linter.generate_moc(self.vault)['status'], 'updated')
        with open(self.target, 'rb') as handle:
            names = api.names(handle.fileno())
            self.assertEqual({name: api.get(handle.fileno(), name) for name in values if name in names}, values)

    @unittest.skipIf(os.name == 'nt', 'POSIX extended attributes')
    def test_a_save_while_the_tags_are_copied_is_refused(self):
        # An editor that saves through a rename leaves the held file alone: only the last check can see it.
        saved = f'Handwritten text\n{START}\nold\n{END}\nAtomik kayıt\n'
        copy = beyin_v3_note_metadata.copy_attributes

        def editor_saves_then_copy(source, path):
            other = self.target.with_name('editor.tmp')
            other.write_text(saved, encoding='utf-8')
            os.replace(other, self.target)
            copy(source, path)

        with patch.object(beyin_v3_note_metadata, 'copy_attributes', editor_saves_then_copy):
            self.assert_refused('changed')
        self.assertEqual(self.target.read_text(encoding='utf-8'), saved)

    def test_a_file_without_one_marker_pair_is_never_rewritten(self):
        for text in ('# Elle yazılmış harita\n- [[a]]\n', f'{START}\nx\n{END}\n{START}\ny\n{END}\n',
                     f'{END}\nters\n{START}\n'):
            with self.subTest(text=text):
                self.write({'knowledge/MOC.md': text})
                before = self.target.read_bytes()
                self.assert_refused('pair')
                self.assertEqual(self.target.read_bytes(), before)

    def test_markers_shown_as_an_example_are_not_the_block(self):
        self.write({'knowledge/a.md': '# A `kod'})
        inline = f'PDF\u2028metni\x0cve dizin `{START}` ile `{END}` arasına yazılır.\n'
        fence = f'```markdown\n{START}\nburası üretilir\n{END}\n```\n'
        header = f'---\nnot: "{START} ile {END} arası"\n---\n'
        for text in (inline, fence, header + '# Harita\n'):
            with self.subTest(text=text, block=False):
                self.target.write_bytes(text.encode('utf-8'))
                self.assert_refused('pair')
                self.assertEqual(self.target.read_bytes(), text.encode('utf-8'))
            for newline in ('\n', '\r\n'):
                with self.subTest(text=text, newline=newline):
                    before = (text + '\n').replace('\n', newline).encode('utf-8')
                    after = ('\n' + inline + fence).replace('\n', newline).encode('utf-8')
                    self.target.write_bytes(before + newline.join((START, 'eski', END)).encode('utf-8') + after)
                    linter.generate_moc(self.vault)
                    data = self.target.read_bytes()
                    self.assertTrue(data.startswith(before) and data.endswith(after), data)
                    self.assertIn(b'knowledge/a.md', data)
                    self.assertEqual(linter.generate_moc(self.vault)['status'], 'unchanged')

    def test_an_update_changes_the_block_only_and_a_second_run_nothing(self):
        for newline, head in (('\n', '# Pano\n\nKendi metnim.\n\n'), ('\r\n', '\ufeff# Başlık\r\nMetin\r\n')):
            with self.subTest(newline=newline):
                head, tail = head.encode(), '\n\n## Yapılacak\n- [ ] Bir'.replace('\n', newline).encode()
                self.target.write_bytes(head + newline.join((START, 'old', END)).encode() + tail)
                self.assertEqual(linter.generate_moc(self.vault)['status'], 'updated')
                data = self.target.read_bytes()
                self.assertTrue(data.startswith(head) and data.endswith(tail), data)
                self.assertIn(b'[[knowledge/a.md|A]]', data)
                self.assertNotIn(b'old', data)
                if newline == '\r\n':
                    self.assertNotIn(b'\n', data.replace(b'\r\n', b''))
                before = os.stat(self.target)
                self.assertEqual(linter.generate_moc(self.vault)['status'], 'unchanged')
                after = os.stat(self.target)
                self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))

    def test_the_file_is_a_plain_markdown_name_in_a_regular_folder(self):
        self.write({'projects/app/Kurallar.md': '# Kurallar\n', '../outside.md': 'User text', '.claude/x.txt': ''})
        before = sorted((self.vault / 'knowledge').iterdir())
        for name in ('../projects/app/Kurallar.md', '../../outside.md', 'sub/MOC.md', 'MOC.txt', '.MOC.md', ' MOC.md'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                linter.generate_moc(self.vault, 'knowledge', name)
        # Instruction, companion and rule file names are refused even where none exists yet.
        for name in ('CLAUDE.md', 'agents.md', 'GEMINI.md', 'Kurallar.md', 'rules.md', 'Soul.md', 'setup-ek.md'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'reserved'):
                linter.generate_moc(self.vault, 'projects/app' if name == 'Kurallar.md' else 'knowledge', name)
        self.assertEqual(sorted((self.vault / 'knowledge').iterdir()), before)
        with self.assertRaises(ValueError):
            linter.generate_moc(self.vault, '.claude')
        self.assertFalse((self.vault / '.claude/MOC.md').exists())
        self.assertEqual((self.vault / 'projects/app/Kurallar.md').read_text(encoding='utf-8'), '# Kurallar\n')
        self.assertEqual((self.root / 'outside.md').read_text(encoding='utf-8'), 'User text')


class ListTest(MocVault):
    def test_a_new_map_through_the_command(self):
        self.write({'knowledge/concepts/solid.md': '# SOLID Principles',
                    'knowledge/patterns/factory.md': '---\ntitle: Factory Pattern\n---\n# Pattern Note'})
        done = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.root / 'state', 'moc',
                                                         '--folder', 'knowledge'], self.root, inherited_env())
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertEqual((result['status'], result['indexed_notes_count']), ('created', 2))
        text = self.target.read_text(encoding='utf-8')
        for line in ('# Knowledge — Map of Content (MOC)', '### Concepts',
                     '- [[knowledge/concepts/solid.md|SOLID Principles]]',
                     '### Patterns', '- [[knowledge/patterns/factory.md|Factory Pattern]]', START, END):
            self.assertIn(line, text.splitlines())

    def test_headings_keep_turkish_letters(self):
        self.write({'knowledge/iş-planı/a.md': '# Not\n', 'knowledge/KİŞİSEL/b.md': '# Not\n'})
        self.assertTrue(self.moc('knowledge/iş-planı', 'Harita.md').startswith('# Knowledge/iş planı '))
        self.assertEqual([line for line in self.moc().splitlines() if line.startswith('### ')],
                         ['### İş planı', '### KİŞİSEL'])

    def test_the_turkish_alphabet_orders_folders_and_titles(self):
        words = ['2027', 'Ada', 'Çilek', 'Demir', 'Işık', 'İzmir', 'Kâğıt', 'Kahve', 'Öneri', 'Şeker', 'Üzüm', 'Zeytin',
                 'Éclair']
        for number, word in enumerate(reversed(words)):
            self.write({f'knowledge/{word}/a.md': '# Not\n', f'knowledge/liste/{number:02}.md': f'# {word}\n'})
        # One title twice: the path decides, not the order on disk.
        self.write({'knowledge/liste/ikinci.md': '# aynı\n', 'knowledge/liste/birinci.md': '# aynı\n'})
        text = self.moc()
        walk = os.walk

        def reversed_files(*args, **kwargs):
            for root, dirs, files in walk(*args, **kwargs):
                yield root, dirs, sorted(files, reverse=True)

        with patch.object(linter.os, 'walk', reversed_files):
            self.assertEqual(self.moc(), text)
        lines = text.splitlines()
        self.assertEqual([line[4:] for line in lines if line.startswith('### ')], words[:8] + ['Liste'] + words[8:])
        listed = [line[len('- [[knowledge/liste/'):-2].split('|') for line in lines if 'knowledge/liste/' in line]
        self.assertEqual([title for _, title in listed], ['2027', 'Ada', 'aynı', 'aynı'] + words[2:])
        self.assertEqual([name for name, title in listed if title == 'aynı'], ['birinci.md', 'ikinci.md'])
        # 'İ'.lower() in Python and JavaScript is an i and a combining dot, not one letter.
        words = ['ışık', 'İğde'.lower(), 'ikaz', 'İzmir'.lower(), 'jandarma']
        self.assertEqual(sorted(reversed(words), key=turkish_order), words)

    def assert_only_temel(self, unlinkable):
        """One block, one link to the one ordinary note, on the first run and on the next."""
        for _ in range(2):
            text = self.moc()
            self.assertEqual((text.count(START), text.count(END)), (1, 1))
            self.assertEqual(self.result['skipped']['unlinkable'], unlinkable)
            self.assertEqual(self.result['indexed_notes_count'], 1)
            links = [(link['file_target'], link['heading']) for link in linter.extract_wikilinks(text)]
            self.assertEqual(links, [('knowledge/Temel.md', None)])
        self.assertEqual(self.result['status'], 'unchanged')

    @unittest.skipIf(os.name == 'nt', POSIX_ONLY)
    def test_a_marker_in_a_name_never_reaches_the_map(self):
        # No heading: the title falls back to the file name, which carries the marker too.
        self.write({'knowledge/Temel.md': '# Temel\n', 'knowledge/x <!-- beyin-moc:end -->.md': 'duz metin\n',
                    'knowledge/y <!-- beyin-moc:start -->.md': '# Toplanti\n',
                    'knowledge/<!-- beyin-moc:end -->/a.md': '# Toplanti\n',
                    'knowledge/satir\n# Enjekte/b.md': '# Toplanti\n'})
        self.assert_only_temel(4)
        self.assertNotIn('Enjekte', self.target.read_text(encoding='utf-8'))

    def test_names_that_hold_link_signs_are_skipped(self):
        names = ['a]]b.md', 'c[[d.md', 'C# notlari.md', 'blok ^ref.md']
        if os.name != 'nt':
            names += ['e|f.md', 'g\nh.md', 'i\rj.md', 'k\u2028l.md']
        self.write({'knowledge/Temel.md': '# Temel\n', **{f'knowledge/{name}': '# Toplanti\n' for name in names}})
        self.assert_only_temel(len(names))
        text = self.target.read_text(encoding='utf-8')
        self.assertEqual(text.splitlines(), text.rstrip('\n').split('\n'))  # no line break came from a name

    def test_ordinary_names_are_listed(self):
        names = {f'knowledge/alt klasör/{name}' for name in (
            'İş planı (v1.2).md', 'Toplantı - 2026, Ara.md', '👨‍💻 kod notu.md', 'a & b + c.md')}
        self.write(dict.fromkeys(names, 'metin\n'))
        self.assertEqual({link['file_target'] for link in linter.extract_wikilinks(self.moc())}, names)
        self.assertEqual((self.result['skipped']['unlinkable'], self.result['indexed_notes_count']), (0, len(names)))

    def test_looping_note_link_does_not_stop_the_moc(self):
        self.write({'knowledge/Temel.md': '# Temel\n'})
        try:
            os.symlink('dongu.md', self.vault / 'knowledge/dongu.md')
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f'symlinks unavailable: {exc}')
        self.assert_only_temel(0)


class TitleTest(MocVault):
    LONG = '---\n' + ''.join(f'k{i}: v{i}\n' for i in range(32))
    # name, the note, the title the map shows
    CASES = (
        ('long-fm', LONG + 'title: Uzun Frontmatter Başlığı\n---\nGövde.\n', 'Uzun Frontmatter Başlığı'),
        ('long-fm-heading', LONG + '---\n# Uzun Başlık\n', 'Uzun Başlık'),
        ('code-first', '```bash\n# kurulum yorumu\necho merhaba\n```\n\n# `beyin.py` Kılavuzu\n',
         '`beyin.py` Kılavuzu'),
        ('empty-title', '---\ntitle:\n---\n# Boş Title Sonrası\n', 'Boş Title Sonrası'),
        ('year', '---\ntitle: 2026\n---\nYıllık özet.\n', '2026'),
        ('indented', 'Giriş\n\n    # Kod yorumu\n\n\t# Sekme yorumu\n\n# Gerçek Başlık\n', 'Gerçek Başlık'),
        ('only-code', '    # Yalnız kod\n', 'only-code'),
        ('closed', '# Kapalı Başlık ##\n', 'Kapalı Başlık'),
        ('closed-space', '# Şifre Politikası ##  \n', 'Şifre Politikası'),
        ('sharp', '# C#\n', 'C#'),
        ('empty-h1', '# ##\n', 'empty-h1'),
        ('empty-then-real', '# #\n\n# Arşiv Başlığı\n', 'Arşiv Başlığı'),
        ('h2-first', '## Alt Başlık\n\n# Müşteri Notu\n', 'Müşteri Notu'),
        ('backslash', '# C:\\Users\\Synthetic\n', 'C:\\Users\\Synthetic'),
        ('link-signs', '# [Taslak] Plan | v2 ]]\n', 'Taslak Plan v2'),
        # A label no file can hold or no link can show gives way to the heading.
        ('surrogate', '---\n{"title": "\\ud800"}\n---\n# Geçerli Başlık\n', 'Geçerli Başlık'),
        ('marker', '---\n{"title": "<!--\\t beyin-moc:end -->"}\n---\n#\tGeçerli\n', 'Geçerli'),
        ('delimiters', '---\n{"title": "[[|]]"}\n---\n#\tGeçerli\n', 'Geçerli'),
        # Numbers and plain words stay as they are spelled.
        ('exponent', '---\ntitle: 1e3\n---\n', '1e3'), ('decimal', '---\ntitle: 1.20\n---\n', '1.20'),
        ('zero', '---\ntitle: -0\n---\n', '-0'),
        ('separator', '---\u2028title: 1.20\n---\n# Başka\n', '1.20'),
        ('number-comment', '---\ntitle: 1.20 # sürüm\n---\n# Başka\n', '1.20 # sürüm'),
        ('text-comment', '---\ntitle: Kılavuz # etiket\n---\n# Başka\n', 'Kılavuz # etiket'),
        ('boolean', '---\ntitle: false\n---\n# Başka\n', 'false'), ('null', '---\ntitle: null\n---\n# Başka\n', 'null'),
        # In a plain label a final quote is part of the name, including an inch mark.
        ('dialogue', '---\ntitle: Dedi ki "Merhaba"\n---\n', 'Dedi ki "Merhaba"'),
        ('single-end', "---\ntitle: Komut 'lint'\n---\n", "Komut 'lint'"),
        ('inches', '---\ntitle: Ekran 27"\n---\n', 'Ekran 27"'),
        # The quotes and escapes of a quoted label are syntax.
        ('double', '---\ntitle: "Toplantı \\"önemli\\""\n---\n', 'Toplantı "önemli"'),
        ('single', "---\ntitle: 'Ali''nin planı'\n---\n", "Ali'nin planı"),
        ('escape', '---\ntitle: "\\u00c7ay molası"\n---\n', 'Çay molası'),
        ('quoted-comment', '---\ntitle: "Plan" # taslak\n---\n', 'Plan'),
        ('folded', '---\ntitle: >-\n  Kira artış oranı\n  nasıl hesaplanır\n---\n',
         'Kira artış oranı nasıl hesaplanır'),
        ('literal', '---\ntitle: |\n  İtiraz dilekçesi #2\n---\n', 'İtiraz dilekçesi #2'),
        ('empty-block', '---\ntitle: >-\n---\nGövde.\n', 'empty-block'),
    )

    def test_the_title_of_a_note(self):
        self.write({f'knowledge/{name}.md': note for name, note, _ in self.CASES}, newline='\n')
        text = self.moc()
        self.assertEqual(self.result['indexed_notes_count'], len(self.CASES))
        self.assertEqual(text.count(END), 1)
        for name, _, title in self.CASES:
            with self.subTest(name):
                self.assertIn(f'- [[knowledge/{name}.md|{title}]]', text.splitlines())
        self.assertEqual(linter.generate_moc(self.vault)['status'], 'unchanged')

    def test_the_title_of_a_note_that_note_create_wrote(self):
        engine = SyncEngine(self.vault, self.root / 'state')
        self.addCleanup(engine.store.close)
        engine.note_create('knowledge/pg-wal.md', 'PostgreSQL WAL ayarları burada.\n',
                           {'id': 'pg-wal', 'title': 'PostgreSQL WAL Rehberi'})
        self.assertIn('- [[knowledge/pg-wal.md|PostgreSQL WAL Rehberi]]', self.moc().splitlines())

    def test_the_title_comes_from_the_snapshot_that_was_checked(self):
        self.write({'knowledge/snapshot.md': '---\n{"title": "Ortak Başlık"}\n---\n'})
        original = linter._moc_skip_reason

        def change_after_check(metadata, relative, *args):
            reason = original(metadata, relative, *args)
            self.write({'knowledge/snapshot.md': '---\n{"visibility": "private", "title": "Gizli Başlık"}\n---\n'})
            return reason

        with patch.object(linter, '_moc_skip_reason', side_effect=change_after_check):
            text = self.moc()
        self.assertIn('[[knowledge/snapshot.md|Ortak Başlık]]', text)
        self.assertNotIn('Gizli Başlık', text)

    def test_front_matter_too_deep_to_parse_leaves_the_note_out(self):
        self.write({'knowledge/deep.md': '---\n{"title":[[0]]}\n---\n# Başlık\n'})
        # The decoder's nesting limit depends on the Python version and platform.
        with patch('beyin_v3_sync.parse', side_effect=RecursionError):
            self.assertEqual(linter.generate_moc(self.vault)['indexed_notes_count'], 0)


class PrivacyTest(MocVault):
    def test_sensitive_archived_and_private_notes_are_left_out(self):
        self.write({'knowledge/public.md': '# Public', 'knowledge/secrets/secret.md': '# SecretCanary',
                    'knowledge/Arşiv/old.md': '# ArchiveCanary', 'knowledge/ARŞİV/older.md': '# UpperCanary',
                    'knowledge/private-note.md': '---\nvisibility: private\n---\n# PrivateCanary'})
        text = self.moc()
        self.assertIn('Public', text)
        self.assertNotIn('Canary', text)

    def test_another_projects_titles_never_reach_a_scoped_context(self):
        # Nested scopes: a MOC over knowledge/ must not carry knowledge/acme titles into a file
        # that another project's explicit context query receives (with and without shared_unscoped).
        notes = {'knowledge/acme/teklif.md': '---\ntitle: Acme birleşme teklifi 42 milyon\n---\n'
                                             'Acme birleşme teklifi gizli.\n',
                 'knowledge/beta/plan.md': '# Beta plan\nBeta birleşme teklifi planı.\n',
                 'knowledge/genel/g.md': '# Genel birleşme teklifi rehberi\nGenel birleşme teklifi notu.\n'}
        for folders, shared, reader, other, listed in (
                ({'knowledge/acme': 'acme', 'knowledge/beta': 'beta'}, True, 'beta', 2, ['knowledge/genel/g.md']),
                ({'knowledge': 'general', 'knowledge/acme': 'acme'}, False, 'general', 1,
                 ['knowledge/beta/plan.md', 'knowledge/genel/g.md'])):
            with self.subTest(shared=shared):
                vault, state = self.root / f'scoped-{reader}', self.root / f'state-{reader}'
                state.mkdir()
                self.write(notes, vault)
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

    def test_the_map_follows_project_fields_visibility_and_trust(self):
        self.write({
            'knowledge/a.md': '---\nproject: acme\n---\n# AcmeCanary\n', 'knowledge/b.md': '# Ortak not\n',
            'knowledge/c.md': '---\nvisibility: public\n---\n# Açık not\n',
            'knowledge/d.md': '---\ntrust: untrusted\n---\n# UntrustedCanary\n',
            'knowledge/e.md': '---\nkind: preference\nstatus: rejected\n---\n# RejectedCanary\n',
            'knowledge/f.md': '# ' + 'Uzun başlık ' * 40 + '\n'})
        # No scope file: a project field alone decides, exactly as retrieval does.
        text = self.moc()
        self.assertIn('Ortak not', text)
        self.assertIn('Açık not', text)
        self.assertNotIn('Canary', text)
        self.assertEqual(self.result['skipped'], {'other_scope': 1, 'narrower_visibility': 0, 'untrusted': 2,
                                                  'local_only': 0, 'unlinkable': 0})
        self.assertTrue(all(len(link['display']) <= linter.MAX_MOC_TITLE_CHARS + 1
                            for link in linter.extract_wikilinks(text)))
        # A public MOC lists only public notes; an acme MOC lists only acme's notes.
        self.write({'knowledge/Herkese.md': f'---\nvisibility: public\n---\n{START}\n{END}\n'})
        text = self.moc(name='Herkese.md')
        self.assertIn('Açık not', text)
        self.assertNotIn('Ortak not', text)
        self.write({'knowledge/Acme.md': f'---\nproject: acme\n---\n{START}\n{END}\n'})
        text = self.moc(name='Acme.md')
        self.assertEqual(self.result['moc_scope'], 'acme')
        self.assertIn('AcmeCanary', text)
        self.assertNotIn('Ortak not', text)

    def test_local_only_titles_stay_out_of_a_remote_readable_map(self):
        self.write({
            'knowledge/acik.md': '# Açık not\n',
            'knowledge/a.md': '---\nremote_allowed: false\n---\n# RemoteCanary\n',
            'knowledge/b.md': '---\nsensitivity: sensitive\n---\n# SensitiveCanary\n',
            'knowledge/Yerel/c.md': '# FolderCanary\n',
            '.beyin-remote.json': '{"local_only_folders": ["knowledge/Yerel"]}'})
        text = self.moc()
        self.assertIn('Açık not', text)
        self.assertNotIn('Canary', text)
        self.assertEqual(self.result['skipped']['local_only'], 3)
        # A MOC that stays local itself still lists them.
        self.write({'knowledge/MOC.md': '---\nremote_allowed: false\n---\n' + text})
        self.assertEqual(linter.generate_moc(self.vault)['skipped']['local_only'], 0)
        before = self.target.read_bytes()
        self.assertEqual(before.count(b'Canary'), 3)
        # An unusable policy decides nothing: the file stays as it was.
        self.write({'.beyin-remote.json': '{'})
        with self.assertRaises(ValueError):
            linter.generate_moc(self.vault)
        self.assertEqual(self.target.read_bytes(), before)

    def test_the_advisor_gate_applies_and_an_older_map_is_corrected(self):
        # Jev never sends a daily/ session log, title included, so a map of the whole vault leaves it out too.
        self.write({'daily/2026-12-24.md': '# DailyCanary\n', 'knowledge/sonra.md': '# LaterCanary\n',
                    'knowledge/acik.md': '---\nhomepage_dependencies: x\n---\n# Açık not\n'})
        text = self.moc('.')
        self.assertIn('Açık not', text)
        self.assertNotIn('daily/', text)
        self.assertEqual(self.result['skipped']['local_only'], 1)
        # A map inside daily/ stays local with its folder.
        self.assertIn('DailyCanary', self.moc('daily'))
        # A note that is kept local later leaves the map on the next run; the user's own text stays.
        text = self.moc()
        self.assertIn('LaterCanary', text)
        self.write({'knowledge/MOC.md': 'Kendi satırım\n' + text,
                    'knowledge/sonra.md': '---\nremote_allowed: false\n---\n# LaterCanary\n'})
        text = self.moc()
        self.assertEqual(self.result['status'], 'updated')
        self.assertTrue(text.startswith('Kendi satırım\n'))
        self.assertNotIn('LaterCanary', text)
        self.assertNotIn('sonra', text)

    def test_generate_moc_rejects_sensitive_and_archive_folders(self):
        for folder in ('Kasa', 'Secrets', 'Arşiv'):
            with self.subTest(folder=folder):
                self.write({f'{folder}/not.md': '# Gizli\n'})
                with self.assertRaisesRegex(ValueError, 'private or archive'):
                    linter.generate_moc(self.vault, folder)
                self.assertFalse((self.vault / folder / 'MOC.md').exists())


if __name__ == '__main__':
    unittest.main()
