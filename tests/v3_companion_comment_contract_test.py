import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_companion as companion


class CompanionCommentContractTest(unittest.TestCase):
    def test_handoff_card_skips_commented_out_cards(self):
        text = (
            '<!--\n'
            '## 2026-12-25 10:00 · eski · aaaaaaaa\n'
            'archived draft\n'
            '-->\n\n'
            '%%\n'
            '## 2026-12-25 11:00 · taslak · bbbbbbbb\n'
            'obsidian comment draft\n'
            '%%\n\n'
            '## 2026-12-26 12:00 · guncel · cccccccc\n'
            'live card\n'
        )
        card = companion.handoff_card(text)
        self.assertIsNotNone(card)
        # starts[0] must point to the first live card, skipping both commented-out cards.
        starts = companion.headings(text, 2)
        self.assertEqual([text[i:].splitlines()[0] for i in starts],
                         ['## 2026-12-26 12:00 · guncel · cccccccc'])
        self.assertIn('guncel · cccccccc', card)
        self.assertIsNone(companion.own_card_span(text, 'aaaaaaaa'))
        self.assertIsNone(companion.own_card_span(text, 'bbbbbbbb'))
        # Live top card is index 0, so own_card_span must return None instead of duplicating it.
        self.assertIsNone(companion.own_card_span(text, 'cccccccc'))

    def test_unclosed_fence_inside_comment_does_not_swallow_headings(self):
        text = (
            '<!--\n'
            '```\n'
            '-->\n'
            '## 2026-12-26 12:00 · guncel · dddddddd\n'
            'live body\n'
        )
        card = companion.handoff_card(text)
        self.assertIsNotNone(card)
        self.assertIn('guncel · dddddddd', card)

        threads = (
            '%%\n'
            '~~~\n'
            '%%\n'
            '### Real Topic\n'
            'Status: open\n'
            'Next: finish task\n'
        )
        found = [threads[i:].splitlines()[0] for i in companion.headings(threads, 3)]
        self.assertEqual(found, ['### Real Topic'])

    def test_thread_overview_ignores_commented_status_and_next(self):
        threads = (
            '## Active\n'
            '<!--\n'
            '### Commented Topic\n'
            'Status: open\n'
            'Next: never show\n'
            '-->\n\n'
            '### Live Topic\n'
            '<!--\n'
            'Next: commented fake step\n'
            '-->\n'
            '%%\n'
            'Status: commented obs status\n'
            '%%\n'
            'Status: open\n'
            'Next: real step\n'
        )
        _, cards = companion.thread_cards(threads)
        self.assertEqual(len(cards), 1)
        overview = cards[0][1]
        self.assertNotIn('Commented Topic', overview)
        self.assertNotIn('never show', overview)
        self.assertNotIn('commented fake step', overview)
        self.assertNotIn('commented obs status', overview)
        self.assertIn('### Live Topic', overview)
        self.assertIn('Status: open', overview)
        self.assertIn('Next: real step', overview)

    def test_comment_only_heading_is_ignored_and_inline_comment_keeps_heading(self):
        text = (
            '### <!-- empty -->\n'
            '### %% empty %%\n'
            '### Real <!-- note -->\n'
            'body\n'
        )
        found = [text[i:].splitlines()[0] for i in companion.headings(text, 3)]
        self.assertEqual(found, ['### Real <!-- note -->'])

    def test_bom_heading_and_checkpoint_marker_preserved(self):
        text = (
            '\ufeff## 2026-12-26 12:00 · top · 11111111 '
            '<!-- beyin-checkpoint:' + 'a' * 64 + ':' + 'b' * 64 + ' -->\n'
            'top body\n'
            '## 2026-12-25 12:00 · own · 22222222\n'
            'own body\n'
        )
        starts = companion.headings(text, 2)
        self.assertEqual(starts[0], 1)
        span = companion.own_card_span(text, '22222222')
        self.assertIsNotNone(span)
        self.assertIn('own body', span)

    def test_item_line_fence_still_hides_example_headings(self):
        text = (
            '- rule\n'
            '  ```\n'
            '  ### Fake\n'
            '  ```\n'
            '### Real\n'
        )
        self.assertEqual([text[i:].splitlines()[0] for i in companion.headings(text, 3)], ['### Real'])


if __name__ == '__main__':
    unittest.main()
