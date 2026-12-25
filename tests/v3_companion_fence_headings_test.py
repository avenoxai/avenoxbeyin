"""Fenced example headings never split live thread or handoff cards. Synthetic only."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion


class FenceHeadingsTest(unittest.TestCase):
    CASES = (
        ('```markdown', '```not-a-close', '```'),
        ('~~~markdown', '~~~ not-a-close', '~~~'),
        ('````markdown', '```', '`````'),
        ('```markdown', '~~~', '```'),
        ('   ```markdown', '   ``` not-a-close', '   ``` \t'),
    )

    def test_heading_offsets_ignore_examples_until_a_bare_matching_close(self):
        for level in (2, 3):
            for newline in ('\n', '\r\n'):
                for opener, invalid_close, closer in self.CASES:
                    with self.subTest(level=level, newline=newline, opener=opener,
                                      invalid_close=invalid_close):
                        first, example, later = ('#' * level + ' ' + label
                                                 for label in ('Current', 'Example', 'Later'))
                        text = newline.join((first, opener, invalid_close, example,
                                             'Example content.', closer, later, 'Live content.'))
                        self.assertEqual(companion.headings(text, level),
                                         [text.index(first), text.index(later)])

    def test_a_block_on_the_line_of_a_list_item_hides_only_itself(self):
        for name, block in (
                ('bullet', '- ```sh\n  npm test\n  ```'), ('number', '1. ~~~\n   npm test\n   ~~~'),
                ('tab', '-\t```sh\n\tnpm test\n\t```'), ('nested', '- - ```sh\n    npm test\n    ```'),
                ('other fence inside', '- ````md\n  ```\n  ````'), ('blank line inside', '- ```sh\n\n  npm test\n  ```'),
                ('ends with its item', '- ```sh\n  npm test\n- sonraki madde'),
                ('inside another block', '~~~md\n- ```sh\n~~~')):
            for newline in ('\n', '\r\n'):
                with self.subTest(name, newline=newline):
                    text = f'### Kurulum\n{block}\nDevam.\n### Fatura\n- KDV\n'.replace('\n', newline)
                    self.assertEqual(companion.headings(text, 3), [0, text.index('### Fatura')])
                    prose = companion.thread_prose(text)
                    self.assertIn('Devam.', prose)
                    self.assertNotIn('npm test', prose)
        # Code at the margin has left its item; the closing line still ends it and hides no topic.
        text = '### Kurulum\n- ```sh\nnpm test\n```\n### Fatura\n'
        self.assertEqual(companion.headings(text, 3), [0, text.index('### Fatura')])
        # A list line or a comment inside the code is no end of it.
        for code in ('- name: x', '# yorum'):
            text = '### Eski\n- ```sh\nnpm test\n```\n- ```yaml\n' + code + '\n```\n\n### Tez\nYarın teslim.\n'
            with self.subTest(code):
                self.assertEqual(companion.headings(text, 3), [0, text.index('### Tez')])

    def test_latest_handoff_keeps_current_tail_after_a_suffixed_fence(self):
        for opener, invalid_close, closer in self.CASES:
            with self.subTest(opener=opener, invalid_close=invalid_close):
                current = ('# Handoff\n## 2026-11-10 12:00\nCurrent work.\n' + opener + '\n' +
                           invalid_close + '\n## 2026-01-01 Example\nExample card.\n' + closer +
                           '\nCURRENT_NEXT_STEP: request the review.\n')
                text = current + '\n## 2026-11-09 12:00\nOLDER_HANDOFF_CANARY\n'
                self.assertEqual(companion.handoff_card(text), current)
                self.assertEqual(companion.latest_handoff(text), current)

    def test_journal_examples_neither_win_the_date_nor_split_the_entry(self):
        for opener, invalid_close, closer in self.CASES:
            with self.subTest(opener=opener):
                example = f'{opener}\n{invalid_close}\n## 2099-01-01\nExample.\n{closer}\n'
                current = '## 2026-11-10\nCurrent.\n' + example + 'Still current.\n'
                older = '## 2026-11-09\nOlder.\n' + example
                for entries in (current + older, older + current):
                    self.assertEqual(companion.excerpt('Journal.md', '\ufeff' + entries), current)

    def test_handoff_keeps_tail_and_only_the_real_archive_pointer(self):
        for title in ('## Previous sessions', '## Önceki oturumlar'):
            with self.subTest(title=title):
                example = f'```markdown\n{title}\nArchive: sample.md\n```\n'
                current = '## 2026-11-10\nCurrent.\n' + example + 'Next: review.\n'
                history = title + '\n' + example + 'Archive: real.md\n## 2026-11-09\nOlder.\n'
                self.assertEqual(companion.excerpt('Last-Session.md', '\ufeff' + current + history),
                                 current + title + '\nArchive: real.md\n')

    def test_inline_fence_after_unicode_line_separator_does_not_hide_real_heading(self):
        for separator in ('\u2028', '\x0c', '\r'):
            with self.subTest(separator=separator):
                old = '## 2026-11-09\nExample' + separator + '```md\n'
                new = '## 2026-11-10\nCurrent.\n'
                self.assertEqual(companion.excerpt('Journal.md', old + new), new)
                history = '## Previous sessions\n## 2026-11-08\nOld.\n'
                self.assertEqual(companion.excerpt('Last-Session.md', old + history), old)

    def test_mid_line_headings_stay_in_the_body(self):
        for separator in ('\u2028', '\x0c', '\r'):
            with self.subTest(separator=separator):
                current = f'## 2026-11-10\nNote{separator}## 2099-01-01\nCurrent.\n'
                self.assertEqual(companion.excerpt('Journal.md', current), current)
                card = f'## 2026-11-10\nNote{separator}## Previous\nNext: review.\n'
                self.assertEqual(companion.excerpt('Last-Session.md', card), card)

    def test_leading_bom_does_not_hide_the_first_heading(self):
        # #1412: Windows editors save Threads.md with a BOM; the opening and checkpoint
        # must still see the heading on the first line.
        for newline in ('\n', '\r\n'):
            with self.subTest(newline=newline):
                text = newline.join(('\ufeff## Active Threads', '### Açık', '- a', '',
                                     '## Closed Threads', '### Eski iş', '- b', ''))
                closed = text.index('## Closed Threads')
                self.assertEqual(companion.headings(text, 2), [1, closed])
                self.assertEqual(companion.thread_section(text), (1, closed))
                self.assertEqual(companion.excerpt('Threads.md', text), text[1:closed])
                self.assertEqual(companion.headings('\ufeff### Açık\n- a\n', 3), [1])
        # The closed heading right after the BOM bounds the section too: with no active heading
        # a new thread goes before the closed section, as it does in a file without a BOM.
        self.assertEqual(companion.thread_section('\ufeff## Closed Threads\n### Eski iş\n- b\n'), (None, 1))
        # A BOM is only a marker at the start of the file, not a heading prefix elsewhere.
        self.assertEqual(companion.headings('# T\n\ufeff## Not\n', 2), [])
        # Without a BOM the section bounds stay as before: a heading after U+2028 or a form
        # feed is not a Markdown line start, so it does not open or close the section.
        for separator in ('\u2028', '\x0c'):
            with self.subTest(separator=separator):
                text = f'## Active Threads\n### Açık\n- a{separator}## Closed Threads\n- b\n'
                self.assertEqual(companion.thread_section(text), (0, None))
                self.assertEqual(companion.thread_section(f'x{separator}## Active Threads\n'),
                                 (None, None))

    def test_unterminated_example_does_not_create_another_handoff(self):
        text = ('## 2026-11-10 12:00\nCurrent work.\n```markdown\n```not-a-close\n'
                '## 2026-01-01 Example\nThis heading is still in the example.\n')
        self.assertEqual(companion.headings(text, 2), [0])
        self.assertEqual(companion.latest_handoff(text), text)

    def test_thread_cards_use_real_topic_boundaries_after_a_suffixed_fence(self):
        text = ('## Active Threads\n### Current\nStatus: current.\nNext: review.\n\n'
                '```markdown\n```not-a-close\n### Example\nExample text.\n```\n\n'
                '### Later\nStatus: waiting.\nNext: follow up.\n')
        prefix, cards = companion.thread_cards(text)
        self.assertEqual(prefix, '## Active Threads\n')
        self.assertEqual([whole.split('\n', 1)[0] for whole, _ in cards],
                         ['### Current', '### Later'])
        self.assertIn('### Example', cards[0][0])  # The full card keeps its source example.
        self.assertEqual(companion.thread_view(text, len(text)), text)

    def test_threads_excerpt_ignores_section_headings_in_examples(self):
        # An example of the file's own layout neither starts nor ends the open topics (#1001).
        live = ('## Active Threads\n### Current\nNext: review.\n'
                '```markdown\n## Closed Threads\n```\n### Later\nNext: follow up.\n\n')
        text = ('# Threads\n```markdown\n## Active Threads\nExample.\n```\n\n' + live +
                '## Closed Threads\nOLD_THREAD_CANARY\n')
        self.assertEqual(companion.excerpt('Threads.md', text), live)
        self.assertEqual(companion.thread_section(text),
                         (text.index(live), text.index('## Closed Threads\nOLD_THREAD_CANARY')))
        archive_first = '# Threads\n## Closed Threads\nOLD_THREAD_CANARY\n## Active Threads\nCurrent.\n'
        self.assertEqual(companion.excerpt('Threads.md', archive_first), '## Active Threads\nCurrent.\n')


if __name__ == '__main__':
    unittest.main()
