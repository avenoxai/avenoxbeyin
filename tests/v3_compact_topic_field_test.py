"""A topic's own next step below its dated updates is the topic's current card: compaction leaves it live.

Synthetic text only.
"""
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3_compact as compact_module  # noqa: E402
import beyin_v3_companion as companion_module  # noqa: E402

DETAIL = 'Ayrıntı cümlesi burada duruyor. ' * 6
NEWEST_FIRST = [f'- 2026-12-{day:02}: Güncelleme {day}. {DETAIL}\n' for day in range(20, 0, -1)]


def topic(updates, below, above='**Durum:** sürüyor\n\n'):
    return ('# Threads\n\n## Active Threads\n\n### Fatura modülü\n' + above + ''.join(updates) + '\n' + below
            + '\n### Başka konu\n**Durum:** bekliyor\n\n## Closed Threads\n')


def moved(text):
    return compact_module.plan(text, 'Threads.md', 2000, 'Arşivlenen metin: `x`')


class TopicFieldTest(unittest.TestCase):
    def test_the_only_next_step_below_the_updates_stays_live(self):
        for below in ('**Sonraki adım:** KDV testi yazılacak.\n', 'Sonraki adım: KDV testi yazılacak.\n',
                      '**Next step:** KDV testi yazılacak,\nardından rapor.\n',
                      '**Sıradaki adım (Ali):** KDV testi yazılacak.\n'):
            for newline in ('\n', '\r\n'):
                for updates in (NEWEST_FIRST, NEWEST_FIRST[::-1]):
                    with self.subTest(below=below, newline=newline, newest_first=updates is NEWEST_FIRST):
                        text = topic(updates, below).replace('\n', newline)
                        result = moved(text)
                        self.assertGreater(result['moved_entries'], 0)
                        self.assertIn(below.replace('\n', newline), result['live'])
                        self.assertNotIn('KDV testi', result['archive'])
                        self.assertIn('2026-12-20', result['live'])
                        self.assertIn('2026-12-01', result['archive'])

    def test_the_opening_shows_the_same_next_step_after_compaction(self):
        text = topic(NEWEST_FIRST, '**Sonraki adım:** KDV testi yazılacak.\n')
        for state in (text, moved(text)['live']):
            self.assertIn('KDV testi', companion_module.thread_cards(state)[1][0][1])

    def test_a_field_that_belongs_to_an_update_moves_with_it(self):
        step = '**Sonraki adım:** ESKI_ADIM\n'
        paragraphs = [f'2026-12-{day:02}: Güncelleme. {DETAIL}\n\n**Sonraki adım:** ADIM_{day:02}\n\n' for day in range(20, 0, -1)]
        for name, text in {
            'each update has one': topic(paragraphs, ''),
            'no blank line above': topic(NEWEST_FIRST + [f'- 2026-11-30: En eski.\n{step}'], ''),
            'indented under the item': topic(NEWEST_FIRST + [f'- 2026-11-30: En eski.\n\n  {step}'], ''),
            'inside a code block': topic(NEWEST_FIRST + [f'- 2026-11-30: En eski.\n\n```\n\n{step}```\n'], ''),
        }.items():
            with self.subTest(name):
                archive = moved(text)['archive']
                self.assertIn('ADIM_01' if name.startswith('each') else 'ESKI_ADIM', archive)


if __name__ == '__main__':
    unittest.main()
