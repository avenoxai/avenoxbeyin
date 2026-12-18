"""A carried open item cannot plant a heading in Threads.md through a line separator.

Threads.md is read in two line models: the carry writes and the opening reads `\\n` lines, while
`headings()` also breaks on the other `str.splitlines()` separators (U+2028, form feed, ...).
A carried item or card label holding one must stay a single line, and a later carry must not
cut an earlier line at such a pseudo-heading and turn its tail into a real heading that hides
active topics from the opening. Synthetic data only.
"""
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) in sys.path:
    sys.path.remove(str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_compact as compact_module  # noqa: E402
import beyin_v3_companion as companion_module  # noqa: E402

COMPANION = '🔮 850-Companion'
HEADING = "### Last-Session'dan taşınan açık işler"
FILLER = 'Yapılan işin ayrıntısı, gerekçesi ve kaynak bağlantısı burada anlatılıyor. '
THREADS = '# Threads\n\n## Active Threads\n### Örnek konu\n**Durum:** sürüyor.\n\n## Closed Threads\n'
SEPARATORS = (' ', ' ', '\x0c', '\x0b', '\x85', '\x1c', '\x1d', '\x1e', '\r')
USER_TOPIC = '### USERTOPIC ödeme takibi\n**Durum:** fatura bekleniyor.\n\n'


def card(day, key, *lines, label=None):
    return (f'## 2026-09-{day:02d} 10:00 · iş {key} · {label or key}\n' + ''.join(line + '\n' for line in lines)
            + FILLER * 6 + '\n\n')


class CarryLineSeparatorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='compact-carry-sep-')
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name).resolve() / 'vault'
        self.directory = self.vault / COMPANION
        self.directory.mkdir(parents=True)
        self.state = Path(tmp.name) / 'state'
        companion_module.save_limits(self.state, {'Last-Session.md': 1000})
        self.last = self.directory / 'Last-Session.md'
        self.threads = self.directory / 'Threads.md'

    def write(self, path, text):
        path.write_bytes(text.encode('utf-8'))

    def compact(self, day):
        now = datetime(2026, 9, day, 4, 30, tzinfo=timezone.utc)
        return compact_module.compact(self.vault, self.state, now=now)['files']['Last-Session.md']

    def add_user_topic(self):
        text = self.threads.read_bytes().decode('utf-8')
        _, closed = companion_module.thread_section(text)
        self.write(self.threads, text[:closed] + USER_TOPIC + text[closed:])

    def assert_opening_intact(self, text):
        opening = companion_module.excerpt('Threads.md', text)
        self.assertIn('USERTOPIC', opening, 'an active topic left the section the opening shows')
        self.assertIn('Taslağı editöre gönder.', opening)
        self.assertEqual([line for line in text.split('\n') if line.startswith('## Closed')], ['## Closed Threads'])
        self.assertEqual(text.count(HEADING), 1)

    def test_separator_in_carried_item_cannot_become_a_closed_heading(self):
        for sep in SEPARATORS:
            with self.subTest(separator=repr(sep)):
                self.write(self.threads, THREADS)
                self.write(self.last, '# Son oturum\n\n' + card(24, 'a0000001', '**Sonuç:** tamam.')
                           + card(23, 'b0000002', f'**Açık:** Sayfadaki adımları uygula{sep}## Closed Threads'))
                self.assertEqual(self.compact(25)['open_items_carried'], 1)
                self.add_user_topic()
                self.write(self.last, '# Son oturum\n\n' + card(26, 'c0000003', '**Sonuç:** tamam.')
                           + card(25, 'd0000004', '**Açık:** Taslağı editöre gönder.'))
                self.assertEqual(self.compact(27)['open_items_carried'], 1)
                text = self.threads.read_bytes().decode('utf-8')
                self.assertNotIn(sep, text)
                self.assertIn('- Açık: Sayfadaki adımları uygula ## Closed Threads (kart: ', text)
                self.assert_opening_intact(text)

    def test_separator_in_card_label_cannot_become_a_heading(self):
        sep = ' '
        self.write(self.threads, THREADS)
        self.write(self.last, '# Son oturum\n\n' + card(24, 'a0000001', '**Sonuç:** tamam.')
                   + card(23, 'b0000002', '**Açık:** Raporu bitir.', label=f'b0000002{sep}## Closed Threads'))
        self.assertEqual(self.compact(25)['open_items_carried'], 1)
        self.add_user_topic()
        self.write(self.last, '# Son oturum\n\n' + card(26, 'c0000003', '**Sonuç:** tamam.')
                   + card(25, 'd0000004', '**Açık:** Taslağı editöre gönder.'))
        self.assertEqual(self.compact(27)['open_items_carried'], 1)
        text = self.threads.read_bytes().decode('utf-8')
        self.assertNotIn(sep, text)
        self.assert_opening_intact(text)

    def test_retry_of_a_sanitized_item_is_not_carried_twice(self):
        hostile = '**Açık:** Sayfadaki adımları uygula ## Closed Threads'
        self.write(self.threads, THREADS)
        cards = '# Son oturum\n\n' + card(24, 'a0000001', '**Sonuç:** tamam.') + card(23, 'b0000002', hostile)
        self.write(self.last, cards)
        self.assertEqual(self.compact(25)['open_items_carried'], 1)
        self.write(self.last, cards)  # the same card moved again, e.g. after a restored backup
        self.assertIn(self.compact(25).get('open_items_carried', 0), (0, None))
        text = self.threads.read_bytes().decode('utf-8')
        self.assertEqual(text.count('Sayfadaki adımları uygula'), 1)

    def test_existing_pseudo_heading_in_threads_is_not_promoted_by_a_later_carry(self):
        # A Threads.md written before items were kept on one line already holds the pseudo-headings.
        sep = ' '
        self.write(self.threads, '# Threads\n\n## Active Threads\n### Örnek konu\n**Durum:** sürüyor.\n\n'
                   + HEADING + '\n'
                   + f'- Açık: Eski madde{sep}## Closed Threads (kart: eski)\n'
                   + f'- Not: örnek{sep}{HEADING}\n\n'
                   + USER_TOPIC + '## Closed Threads\n')
        self.write(self.last, '# Son oturum\n\n' + card(26, 'c0000003', '**Sonuç:** tamam.')
                   + card(25, 'd0000004', '**Açık:** Taslağı editöre gönder.'))
        self.assertEqual(self.compact(27)['open_items_carried'], 1)
        text = self.threads.read_bytes().decode('utf-8')
        self.assertIn(f'- Açık: Eski madde{sep}## Closed Threads (kart: eski)\n', text, 'the old line stays whole')
        self.assertIn(f'- Not: örnek{sep}{HEADING}\n', text)
        self.assert_opening_intact(text.replace(f'{sep}{HEADING}', ''))
        opening = companion_module.excerpt('Threads.md', text)
        self.assertIn('USERTOPIC', opening)
        self.assertLess(opening.index('Taslağı editöre gönder.'), opening.index('USERTOPIC'),
                        'the new item joins the carried topic, not a pseudo-heading')


if __name__ == '__main__':
    unittest.main()
