"""Carrying an open item cannot turn a line separator into a real Markdown heading."""
import unittest
import v3_compact_archive_guard_test as fixture
from v3_compact_archive_guard_test import FILLER, THREADS, companion_module

HEADING = "### Last-Session'dan taşınan açık işler"
SEPARATORS = ('\u2028', '\u2029', '\x0c', '\x0b', '\x85', '\x1c', '\x1d', '\x1e', '\r')
USER_TOPIC = '### USERTOPIC ödeme takibi\n**Durum:** fatura bekleniyor.\n\n'


def card(day, key, *lines, label=None):
    return (f'## 2026-09-{day:02d} 10:00 · iş {key} · {label or key}\n' + ''.join(line + '\n' for line in lines)
            + FILLER * 6 + '\n\n')


class CarryLineSeparatorTest(fixture.Base):
    def carry(self, day, items):
        self.write(self.last, '# Son oturum\n\n' + items)
        report = self.compact(fixture.NOW.replace(day=day))['files'][self.last.name]
        return report.get('open_items_carried', 0)

    def carry_again(self):
        new = card(26, 'c0000003', '**Sonuç:** tamam.') + card(25, 'd0000004', '**Açık:** Taslağı editöre gönder.')
        self.assertEqual(self.carry(27, new), 1)
        return self.threads.read_bytes().decode()

    def assert_opening_intact(self, text):
        opening = companion_module.excerpt('Threads.md', text)
        self.assertIn('USERTOPIC', opening, 'an active topic left the section the opening shows')
        self.assertIn('Taslağı editöre gönder.', opening)
        self.assertEqual([line for line in text.split('\n') if line.startswith('## Closed')], ['## Closed Threads'])
        self.assertEqual(text.count(HEADING), 1)

    def test_separators_in_items_and_labels_do_not_end_active_topics(self):
        for sep, in_label in [(c, False) for c in SEPARATORS] + [('\u2028', True)]:
            with self.subTest(separator=repr(sep), label=in_label):
                self.write(self.threads, THREADS)
                suffix = sep + '## Closed Threads'
                item = '**Açık:** Sayfadaki adımları uygula' + ('' if in_label else suffix)
                label = 'b0000002' + (suffix if in_label else '')
                cards = card(24, 'a0000001', 'tamam.') + card(23, 'b0000002', item, label=label)
                self.assertEqual(self.carry(25, cards), 1)
                if sep == '\u2028' and not in_label:
                    self.assertFalse(self.carry(25, cards))  # retry after restoring a backup
                    self.assertEqual(self.threads.read_bytes().decode().count('Sayfadaki adımları uygula'), 1)
                text = self.threads.read_bytes().decode()
                _, closed = companion_module.thread_section(text)
                self.write(self.threads, text[:closed] + USER_TOPIC + text[closed:])
                text = self.carry_again()
                self.assertNotIn(sep, text)
                if not in_label:
                    self.assertIn('Sayfadaki adımları uygula ## Closed Threads', text)
                self.assert_opening_intact(text)

    def test_existing_pseudo_heading_in_threads_is_not_promoted_by_a_later_carry(self):
        # A Threads.md written before items were kept on one line already holds the pseudo-headings.
        sep = '\u2028'
        self.write(self.threads, '# Threads\n\n## Active Threads\n### Örnek konu\n**Durum:** sürüyor.\n\n'
                   + HEADING + '\n'
                   + f'- Açık: Eski madde{sep}## Closed Threads (kart: eski)\n'
                   + f'- Not: örnek{sep}{HEADING}\n\n'
                   + USER_TOPIC + '## Closed Threads\n')
        text = self.carry_again()
        self.assertIn(f'- Açık: Eski madde{sep}## Closed Threads (kart: eski)\n', text, 'the old line stays whole')
        self.assertIn(f'- Not: örnek{sep}{HEADING}\n', text)
        self.assert_opening_intact(text.replace(f'{sep}{HEADING}', ''))
        opening = companion_module.excerpt('Threads.md', text)
        self.assertIn('USERTOPIC', opening)
        self.assertLess(opening.index('Taslağı editöre gönder.'), opening.index('USERTOPIC'),
                        'the new item joins the carried topic, not a pseudo-heading')


if __name__ == '__main__':
    unittest.main()
