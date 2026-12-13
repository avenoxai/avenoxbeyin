"""Bulk agent preview/send: one card whose file name the agent cannot use is skipped, not fatal.

A `tur: yakala` note put into the inbox by another tool or a synced device may carry a name
that is legal on macOS/Linux but unusable for an agent job (a ':' or a Windows device name).
Such a card is reported under `atlanan` like an oversized or non-UTF-8 note; every other
card stays previewable and sendable, and selecting the bad card by id names it.
"""
import os
import unittest

import v3_yakala_toplu_ajan_test as toplu

yakala = toplu.yakala

CARD = ('---\ntur: yakala\ndurum: bekliyor\nurl: https://example.com/{0}\n'
        'yakalandi: 2026-12-01T10:00:00+00:00\n---\n\n# Baslik\n\n## Neden\n\nOzetle\n')


@unittest.skipIf(os.name == 'nt', 'Windows cannot create these file names, so the card cannot exist there.')
class BatchUnsupportedCardNameTest(toplu.BatchFiles):
    BAD_NAMES = ('Toplanti: notlar.md', 'nul.md', 'COM1.md')

    def setUp(self):
        super().setUp()
        _, self.good = self.card(why='Bu kaynagi incele.')
        self.inbox = self.good['path'].parent

    def add_bad(self, name):
        path = self.inbox / name
        path.write_text(CARD.format('b'), encoding='utf-8')
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        return path

    def test_preview_skips_the_bad_name_and_keeps_every_other_card(self):
        self.configure()
        for name in self.BAD_NAMES:
            with self.subTest(name=name):
                bad = self.add_bad(name)
                preview = self.bulk()
                self.assertEqual(preview['status'], 'toplu_onizleme')
                self.assertEqual(preview['secilen'], 1)
                self.assertEqual({row['id'] for row in preview['kartlar']}, {self.good['id']})
                skipped = {row['id']: row['neden'] for row in preview['atlanan']}
                self.assertIn(bad.stem, skipped)
                self.assertIn('yeniden adlandir', skipped[bad.stem])
                bad.unlink()

    def test_cli_preview_with_explicit_id_of_a_valid_card_is_not_blocked(self):
        self.configure()
        self.add_bad('Toplanti: notlar.md')
        result = self.cli(['ajan-toplu', self.good['id'], '--istek', 'Ozetle', '--json'])
        self.assertEqual(result['status'], 'toplu_onizleme')
        self.assertEqual([row['id'] for row in result['kartlar']], [self.good['id']])

    def test_selecting_the_bad_card_by_id_names_it(self):
        self.configure()
        bad = self.add_bad('Toplanti: notlar.md')
        with self.assertRaisesRegex(ValueError, 'Kart okunamadi: ' + bad.stem):
            self.bulk(ids=[bad.name])
        self.no_submissions()

    def test_send_queues_the_valid_card_and_leaves_the_bad_one_alone(self):
        self.configure()
        bad = self.add_bad('nul.md')
        before = bad.read_bytes()
        result = self.submit()
        self.assertEqual([member['card_id'] for member in self.members(result)], [self.good['id']])
        self.assertEqual(before, bad.read_bytes())


if __name__ == '__main__':
    unittest.main()
