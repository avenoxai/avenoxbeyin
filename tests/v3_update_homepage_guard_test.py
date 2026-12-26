"""Rollback's homepage guard reads notes the way the runtime does.

Only a real bound homepage blocks a rollback to a reader without the homepage
policy: `workspace_homepage: true` as a frontmatter key, or a binding/creation
marker in the body. Text that merely quotes those words (a captured page, a
forum paste) does not, special files never hang the scan, and a block names the
notes that caused it.
"""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

from v3_update_test import load_updater


class HomepageRollbackGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.updater = load_updater()
        # The current runtime carries the policy; the rollback target has no homepage reader.
        self.module = self.vault / '.claude/scripts/beyin_v3_homepages.py'
        self.module.parent.mkdir(parents=True)
        self.module.write_bytes(b'HOMEPAGE_ROLLBACK_POLICY = 1\n')
        backup = dict(schema=1, vault=str(self.vault), direction='update', operations=[
            dict(scope='vault', name='.claude/scripts/beyin_v3_homepages.py',
                 old=None, new=self.updater.encode(self.module.read_bytes()))])
        (self.state / 'last-update.json').write_text(json.dumps(backup))

    def write(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        return path

    def assert_rolls_back(self):
        result = self.updater.rollback(self.vault, self.state)
        self.assertEqual(result['status'], 'uninstalled')
        self.assertFalse(self.module.exists())

    def assert_blocked(self, *names):
        with self.assertRaisesRegex(ValueError, 'rollback blocked') as caught:
            self.updater.rollback(self.vault, self.state)
        for name in names:
            self.assertIn(name, str(caught.exception))
        self.assertTrue(self.module.exists())
        self.assertFalse((self.state / 'update-journal.json').exists())
        return str(caught.exception)

    def test_quoted_homepage_words_in_captured_text_do_not_block(self):
        quote = 'Forum alintisi: ayarlarda workspace_homepage: true yazinca ana sayfa acilir.'
        self.write('Inbox/Yakala/kart.md',
                   '---\ntur: "yakala"\nbaslik: "' + quote + '"\nvisibility: "private"\n---\n\n'
                   '# ' + quote + '\n\n## Secim\n\n> ' + quote + '\n')
        self.write('notes/Ayar.md', 'Obsidian icin `workspace_homepage: true` ve "workspace_homepage": True yaz.\n')
        self.write('notes/Json.md', '---\n{"title": "\'workspace_homepage\': true"}\n---\nBody.\n')
        self.write('notes/Bos.md', '---\nworkspace_homepage: false\n---\nworkspace_homepage: true\n')
        self.assert_rolls_back()

    def test_bound_homepage_frontmatter_blocks_and_is_named(self):
        self.write('notes/Ana Sayfa.md', '---\ntitle: Ana\nworkspace_homepage: true\n---\n# Ana\n')
        self.write('notes/Diger.md', 'Ordinary note.\n')
        message = self.assert_blocked('notes/Ana Sayfa.md')
        self.assertNotIn('Diger', message)

    def test_frontmatter_flag_spellings_still_block(self):
        # BOM, CRLF and a trailing comment as the runtime reads them, JSON frontmatter on one or
        # several lines, and an unterminated header (unknown Markdown fails closed).
        for text in ('\ufeff---\r\ntitle: Ana\r\nworkspace_homepage: true # baglandi\r\n---\r\nGovde\r\n',
                     '---\n{"title": "Ana", "workspace_homepage": true}\n---\nOld copied value\n',
                     '---\n{"workspace_homepage":\n  true}\n---\n',
                     '---\ntitle: Ana\nworkspace_homepage: true\n'):
            with self.subTest(text=text[:120]):
                self.write('notes/Page.md', text)
                self.assert_blocked('notes/Page.md')

    def test_body_markers_block_even_without_the_flag(self):
        cell = ('- **Tarih:** <!-- beyin-field:{"field": "facts.tarih", "record_id": "x", '
                '"source": "notes/Kaynak.md"} -->12 Nisan<!-- /beyin-field --> _(salt okunur)_\n')
        for text in ('---\ntitle: Ana\n---\n' + cell,
                     '# Ana\n\n' + cell,
                     '---\ntitle: Ana\n---\n<!-- beyin-homepage-create:' + '0' * 64 + ' -->\n',
                     # Past the first read and split across two later reads.
                     '---\ntitle: Ana\n---\n' + 'x' * (1024 * 1024 + 65536 - 10) + cell):
            with self.subTest(text=text[:120]):
                self.write('notes/Page.md', text)
                self.assert_blocked('notes/Page.md')

    def test_markers_inside_frontmatter_values_do_not_block(self):
        self.write('notes/Kart.md', '---\nbaslik: "<!-- beyin-field: alintisi"\n---\nGovde.\n')
        self.assert_rolls_back()

    def test_trees_no_runtime_indexes_are_skipped(self):
        bound = '---\nworkspace_homepage: true\n---\n<!-- beyin-field:{} -->\n'
        for relative in ('.git/notes/x.md', 'node_modules/pkg/README.md', 'Inbox/.ham/kayit.md'):
            self.write(relative, bound)
        self.assert_rolls_back()

    def test_block_lists_a_bounded_number_of_notes(self):
        for index in range(7):
            self.write(f'notes/Sayfa{index}.md', '---\nworkspace_homepage: true\n---\n')
        message = self.assert_blocked()
        self.assertEqual(sum(f'notes/Sayfa{index}.md' in message for index in range(7)), 5)
        self.assertIn('2 more', message)

    def test_block_names_all_five_notes_whatever_marks_them(self):
        # The first marker starts five bytes before the end of the first MiB the scan reads.
        notes = {'split.md': 'x' * (1024 * 1024 - 5) + '<!-- beyin-field:{} -->',
                 'damaged.md': '---\n{"workspace_homepage": true,}\n---\n',
                 'case.MD': '---\nworkspace_homepage: true\n---\n',
                 'one.md': '<!-- beyin-homepage-create:1 -->', 'two.md': '<!-- beyin-field:{} -->'}
        for name, text in notes.items():
            self.write(name, text)
        self.assertNotIn(' more)', self.assert_blocked(*notes))

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'FIFOs are a POSIX file type')
    def test_fifo_named_markdown_does_not_hang_rollback(self):
        self.write('notes/Page.md', 'Human note.\n')
        fifo = self.vault / 'notes/x.md'
        os.mkfifo(fifo)
        outcome = {}

        def run():
            try:
                outcome['result'] = self.updater.rollback(self.vault, self.state)
            except BaseException as exc:  # reported below on the main thread
                outcome['error'] = exc

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(120)
        if worker.is_alive():
            # Release the blocked reader so the test process can exit.
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(30)
            self.fail('rollback blocked on a FIFO named *.md')
        self.assertNotIn('error', outcome, outcome.get('error'))
        self.assertEqual(outcome['result']['status'], 'uninstalled')
        self.assertTrue(fifo.exists())


if __name__ == '__main__':
    unittest.main()
