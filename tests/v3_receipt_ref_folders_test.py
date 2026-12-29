"""The receipt gate resolves each folder of the refs once, and decides as if it had resolved every ref."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_projections as projections


class ReceiptRefFoldersTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.vault = self.base / 'vault'
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('CREATE TABLE metadata(key,value); CREATE TABLE markdown_sources(id,source);'
                              'CREATE TABLE records(id,payload)')

    def note(self, relative, visibility='internal'):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('not\n', encoding='utf-8')
        self.db.execute('INSERT INTO markdown_sources VALUES (?,?)', (relative, relative))
        self.db.execute('INSERT INTO records VALUES (?,?)', (relative, json.dumps(
            {'id': relative, 'source': relative, 'text': 'not', 'visibility': visibility})))
        return relative

    def hidden(self, refs):
        return projections._hidden_ref_sources(self.db, refs, self.vault)

    def test_many_notes_of_one_folder_are_one_resolve(self):
        refs = [self.note(f'notlar/ev/{number}.md', 'private' if number == 7 else 'internal') for number in range(60)]
        with mock.patch.object(os.path, 'realpath', side_effect=os.path.realpath) as realpath:
            self.assertEqual(self.hidden(refs), {'notlar/ev/7.md'})
        self.assertLess(realpath.call_count, 10)

    def test_paths_that_leave_the_vault_stay_hidden_beside_plain_notes(self):
        plain = [self.note('kök.md'), self.note('notlar/a.md'), self.note('notlar/b.md')]
        checkout = self.note('repo/src/c.md')
        (self.vault / 'repo/.git').write_text('gitdir: x\n', encoding='utf-8')
        (self.base / 'dış').mkdir()
        (self.base / 'dış/a.md').write_text('dışarıda\n', encoding='utf-8')
        refs = plain + ['/kök.md', '../dış/a.md', 'notlar/../../dış/a.md', 'notlar/', 'notlar/yok.md', checkout]
        try:
            os.symlink(self.base / 'dış', self.vault / 'bağ', target_is_directory=True)
            os.symlink(self.base / 'dış/a.md', self.vault / 'notlar/bağ.md')
            refs += ['bağ/a.md', 'notlar/bağ.md']
        except OSError:
            pass  # Windows without the symlink right: the other shapes still count
        for order in (refs, refs[::-1]):
            self.assertEqual(self.hidden(order), set(refs) - set(plain))

    def test_any_failed_look_at_the_index_stops_the_reader(self):
        self.note('Notlar/Gizli.md', 'private')
        real = self.db.execute
        # The rows of the refs, 500 at a time; the names in the index; the rows of the name that was found.
        for refs, looks in (['notlar/gizli.md'], 3), ([*(f'a/{n}.md' for n in range(500)), 'notlar/gizli.md'], 4):
            for failing in range(1, looks + 2):
                asked = []

                def execute(sql, *values):
                    if 'FROM markdown_sources' in sql:
                        asked.append(sql)
                        if len(asked) == failing:
                            raise sqlite3.OperationalError('database is locked')
                    return real(sql, *values)
                with self.subTest(refs=len(refs), failing=failing):
                    if failing > looks:
                        self.assertEqual(projections._hidden_ref_sources(mock.Mock(execute=execute), refs), {'notlar/gizli.md'})
                    else:
                        with self.assertRaises(sqlite3.OperationalError):
                            projections._hidden_ref_sources(mock.Mock(execute=execute), refs)

    def test_a_database_without_a_source_index_is_read(self):
        bare = sqlite3.connect(':memory:')
        self.addCleanup(bare.close)
        self.assertEqual(projections._hidden_ref_sources(bare, ['notlar/a.md']), set())


if __name__ == '__main__':
    unittest.main()
