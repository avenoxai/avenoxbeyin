"""Rollback's homepage guard reads notes the way the runtime does."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

from v3_update_test import load_updater


class HomepageRollbackGuardTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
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

    def test_quotations_and_unindexed_files_do_not_block(self):
        quote = 'Forum alintisi: ayarlarda workspace_homepage: true yazinca ana sayfa acilir.'
        self.write('Inbox/Yakala/kart.md',
                   '---\ntur: "yakala"\nbaslik: "' + quote + '"\nvisibility: "private"\n---\n\n'
                   '# ' + quote + '\n\n## Secim\n\n> ' + quote + '\n')
        self.write('notes/Ayar.md', 'Obsidian icin `workspace_homepage: true` ve "workspace_homepage": True yaz.\n')
        self.write('notes/Json.md', '---\n{"title": "\'workspace_homepage\': true"}\n---\nBody.\n')
        self.write('notes/Bos.md', '---\nworkspace_homepage: false\n---\nworkspace_homepage: true\n')
        self.write('notes/Kart.md', '---\nbaslik: "<!-- beyin-field: alintisi"\n---\nGovde.\n')
        for relative in ('.git/notes/x.md', 'node_modules/pkg/README.md', 'Inbox/.ham/kayit.md'):
            self.write(relative, '---\nworkspace_homepage: true\n---\n<!-- beyin-field:{} -->\n')
        self.assert_rolls_back()

    def test_homepages_block_and_name_only_the_affected_notes(self):
        self.write('notes/Diger.md', 'Ordinary note.\n')
        header = '---\ntitle: Ana\n---\n'
        cell = ('- **Tarih:** <!-- beyin-field:{"field": "facts.tarih", "record_id": "x", '
                '"source": "notes/Kaynak.md"} -->12 Nisan<!-- /beyin-field --> _(salt okunur)_\n')
        for text in ('---\ntitle: Ana\nworkspace_homepage: true\n---\n# Ana\n',
                     '\ufeff---\r\ntitle: Ana\r\nworkspace_homepage: true # baglandi\r\n---\r\nGovde\r\n',
                     '---\n{"title": "Ana", "workspace_homepage": true}\n---\nOld copied value\n',
                     '---\n{"workspace_homepage":\n  true}\n---\n',
                     '---\ntitle: Ana\nworkspace_homepage: true\n',  # unterminated
                     header + cell, '# Ana\n\n' + cell,
                     header + '<!-- beyin-homepage-create:' + '0' * 64 + ' -->\n',
                     header + 'x' * (1024 * 1024 + 65536 - 10) + cell):  # spans later reads
            with self.subTest(text=text[:120]):
                self.write('notes/Ana Sayfa.md', text)
                self.assertNotIn('Diger', self.assert_blocked('notes/Ana Sayfa.md'))

    def test_block_lists_a_bounded_number_of_notes(self):
        # The first marker starts five bytes before the end of the first MiB the scan reads.
        notes = {'split.md': 'x' * (1024 * 1024 - 5) + '<!-- beyin-field:{} -->',
                 'damaged.md': '---\n{"workspace_homepage": true,}\n---\n',
                 'case.MD': '---\nworkspace_homepage: true\n---\n',
                 'one.md': '<!-- beyin-homepage-create:1 -->', 'two.md': '<!-- beyin-field:{} -->'}
        for name, text in notes.items():
            self.write(name, text)
        self.assertNotIn(' more)', self.assert_blocked(*notes))
        for name in ('six.md', 'seven.md'):
            self.write(name, notes['case.MD'])
        message = self.assert_blocked()
        self.assertEqual(sum(name in message for name in (*notes, 'six.md', 'seven.md')), 5)
        self.assertIn('2 more', message)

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

    def test_symlinked_scripts_folder_with_policy_allows_rollback(self):
        self.write('notes/Ana.md', '---\nworkspace_homepage: true\n---\n# Ana\n')
        shared = self.vault / 'shared/scripts/beyin_v3_homepages.py'
        shared.parent.mkdir(parents=True)
        new_bytes = b'HOMEPAGE_ROLLBACK_POLICY = 1\n# new\n'
        old_bytes = b'HOMEPAGE_ROLLBACK_POLICY = 1\n# old\n'
        shared.write_bytes(new_bytes)
        backup = dict(schema=1, vault=str(self.vault), direction='update', operations=[
            dict(scope='vault', name='shared/scripts/beyin_v3_homepages.py',
                 old=self.updater.encode(old_bytes), new=self.updater.encode(new_bytes))])
        (self.state / 'last-update.json').write_text(json.dumps(backup))
        result = self.updater.rollback(self.vault, self.state)
        self.assertEqual(result['status'], 'uninstalled')
        self.assertEqual(shared.read_bytes(), old_bytes)

        # Preserved behavior: a rollback target without the policy must still be blocked.
        shared.write_bytes(new_bytes)
        legacy_backup = dict(schema=1, vault=str(self.vault), direction='update', operations=[
            dict(scope='vault', name='shared/scripts/beyin_v3_homepages.py',
                 old=self.updater.encode(b'# legacy without policy\n'), new=self.updater.encode(new_bytes))])
        (self.state / 'last-update.json').write_text(json.dumps(legacy_backup))
        with self.assertRaisesRegex(ValueError, 'rollback blocked') as caught:
            self.updater.rollback(self.vault, self.state)
        self.assertIn('notes/Ana.md', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
