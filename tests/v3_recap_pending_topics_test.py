"""`recap --human`: the pending section shows a bounded number of open topics.

Every other list of the plain summary stops at the shown limit and says how many are left out;
the open topics of Threads.md used to be printed one by one, so the section grew with the file.
"""
import unittest

from v3_product_test import InstalledVault

COMPANION = '\U0001F52E 850-Companion'
PENDING, ATTENTION = '## Bekleyenler', '## Sizden beklenen'
TOPICS = 20
SHOWN = 15


class PendingTopicsTest(InstalledVault):
    def setUp(self):
        super().setUp()
        self.seed(COMPANION + '/Threads.md', '## Active Threads\n' + ''.join(
            f'### Konu {n:02d}\n**Next:** adım {n:02d}\n\n' for n in range(TOPICS)))

    def pending(self):
        text = self.output('recap', '--human')
        rest = text[text.index(PENDING) + len(PENDING):]
        return rest[:rest.index(ATTENTION)]

    def test_open_topics_past_the_shown_limit_are_counted_not_printed(self):
        pending = self.pending()
        self.assertEqual(pending.count('- Açık konu "'), SHOWN, pending)
        self.assertIn('- Açık konu "Konu 00" için sıradaki adım: adım 00.', pending)
        self.assertIn(f'- Ayrıca {TOPICS - SHOWN} açık konu daha bulunuyor.', pending)
        self.assertNotIn('Konu 15', pending)


if __name__ == '__main__':
    unittest.main()
