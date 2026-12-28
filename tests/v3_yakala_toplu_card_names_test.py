"""One unsupported filename must not block the rest of the batch."""
import os
import unittest

import v3_yakala_toplu_ajan_test as toplu

@unittest.skipIf(os.name == 'nt', 'Windows cannot create these file names, so the card cannot exist there.')
class BatchUnsupportedCardNameTest(toplu.BatchFiles):
    def test_bad_names_are_skipped_unless_explicitly_selected(self):
        self.configure()
        _, good = self.card(why='Bu kaynagi incele.')
        original = good['path'].read_bytes()
        bad = [good['path'].with_name(n) for n in ('Toplanti: notlar.md', 'nul.md', 'COM1.md')]
        for path in bad:
            path.write_bytes(original)
        preview = self.bulk()
        self.assertEqual([row['id'] for row in preview['kartlar']], [good['id']])
        skipped = {row['id']: row['neden'] for row in preview['atlanan']}
        for path in bad:
            self.assertIn('yeniden adlandir', skipped[path.stem])
            with self.assertRaisesRegex(ValueError, path.stem):
                self.bulk(ids=[path.name])
        result = self.cli(['ajan-toplu', good['id'], '--istek', 'Ozetle', '--json'])
        self.assertEqual([row['id'] for row in result['kartlar']], [good['id']])
        self.no_submissions()
        self.assertEqual([job['card_id'] for job in self.members(self.submit())], [good['id']])
        for path in bad:
            self.assertEqual(path.read_bytes(), original)

if __name__ == '__main__':
    unittest.main()
