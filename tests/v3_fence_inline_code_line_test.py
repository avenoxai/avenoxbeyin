"""A line such as ```kod``` is inline code, not the start of a fenced block. Synthetic only.

CommonMark: the info string of a backtick fence holds no backtick, and a closing fence carries
nothing but spaces. A reader that takes the line for an opener skips the rest of the note.
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion
import beyin_v3_lint as lint
import beyin_v3_notes as notes
import beyin_v3_passage as passage
import beyin_v3_references as references
import beyin_v3_triage as triage
from beyin_v3_checkpoint import run_checkpoint
from beyin_v3_sync import SyncEngine

INLINE = ('```kod```', '```kod``` ile dene', '   ````a```b````', '```a`b')
# (opener, a line that is not its closer, closer)
FENCES = (('```python', '```not-a-close', '```'), ('```', '```kod```', '``` \t'),
          ('~~~ a`b', '~~~ not-a-close', '~~~~'))


class InlineCodeLineTest(unittest.TestCase):
    def test_lint_reads_links_and_headings_after_the_line(self):
        for line in INLINE:
            for newline in ('\n', '\r\n'):
                with self.subTest(line=line, newline=newline):
                    text = newline.join(('# Not', line, '## Sonra', '[[yok-not]]', '[x](yok.md)', ''))
                    self.assertEqual([row['file_target'] for row in lint.extract_wikilinks(text)], ['yok-not'])
                    self.assertEqual([row['file_target'] for row in lint.extract_markdown_links(text)], ['yok.md'])
                    self.assertEqual(lint._headings(text), {'not', 'sonra'})

    def test_doctor_lists_dead_links_after_the_line(self):
        with tempfile.TemporaryDirectory(prefix='v3-fence-inline-') as tmp:
            vault = Path(tmp)
            for line in INLINE:
                with self.subTest(line=line):
                    (vault / 'AGENTS.md').write_text(f'# Talimat\n{line}\n[[Silinmiş Not]]\n', encoding='utf-8')
                    dead = references.check(vault)['dead']
                    self.assertEqual([(row['line'], row['target']) for row in dead], [(3, 'Silinmiş Not')])

    def test_search_passages_keep_their_section_after_the_line(self):
        for line in INLINE:
            with self.subTest(line=line):
                text = f'# Not\n\n{line}\n\n## Teslimat\n\nCuma günü.\n'
                self.assertEqual([(head, text[start:end]) for head, start, end in passage.split_blocks(text)],
                                 [('Not', line.strip()), ('Not > Teslimat', 'Cuma günü.')])

    def test_passages_cached_by_an_older_release_are_split_again(self):
        # The cache key is the note, not the splitter: an unchanged note keeps its old passages.
        text = '# Not\n\n```kod```\n\n## Teslimat\n\nCuma günü.\n'
        record = {'id': 'not', 'source': 'knowledge/not.md', 'title': 'Not', 'text': text}
        with tempfile.TemporaryDirectory(prefix='v3-fence-inline-') as tmp:
            heads = [row[1] for row in passage.build(tmp, [record]).passages]
            cache = Path(tmp) / passage.CACHE_NAME
            blob = json.loads(cache.read_text(encoding='utf-8'))
            blob['version'] = 2  # 3.30.0: the inline line opened a fence that hid the second heading
            blob['records'] = {key: [['Not', 0, len(text), 'kod teslimat cuma', '']] for key in blob['records']}
            cache.write_text(json.dumps(blob), encoding='utf-8')
            self.assertEqual([row[1] for row in passage.build(tmp, [record]).passages], heads)
            self.assertEqual(heads, ['Not', 'Not > Teslimat'])

    def test_companion_reads_headings_rules_and_prose_after_the_line(self):
        for line in INLINE:
            with self.subTest(line=line):
                text = f'## Bir\n{line}\n## İki\n- kural\n'
                self.assertEqual(companion.headings(text, 2), [0, text.index('## İki')])
                self.assertEqual(companion.rule_starts(text), [text.index('- kural')])
                self.assertEqual(companion.thread_prose(text), text)
                self.assertEqual(list(notes._rule_lines(text)), ['- kural'])

    def test_a_block_on_the_line_of_a_list_item_hides_no_rule_and_no_open_topic(self):
        for block in ('- ```sh\n  npm test\n  ```\n', '1. ~~~\n   npm test\n   ~~~\n', '- ```sh\nnpm test\n```\n'):
            with self.subTest(block=block):
                text = f'# Kurallar\n{block}- kural\n'
                self.assertEqual(companion.rule_starts(text), [text.index(block), text.index('- kural')])
                self.assertEqual(list(notes._rule_lines(text))[1:], ['- kural'])
                lines = f'### Kurulum\n{block}### Fatura\n- KDV\n'.splitlines()
                self.assertEqual(list(triage._unfenced_thread_lines(lines)), ['### Kurulum', '### Fatura', '- KDV'])

    def test_checkpoint_updates_the_existing_topic_after_the_line(self):
        with tempfile.TemporaryDirectory(prefix='v3-fence-inline-') as tmp:
            vault, state = Path(tmp) / 'vault', Path(tmp) / 'state'
            folder = vault / '🔮 850-Companion'
            folder.mkdir(parents=True)
            state.mkdir()
            (folder / 'Last-Session.md').write_text('# Son oturum\n', encoding='utf-8')
            threads = folder / 'Threads.md'
            threads.write_text('# Threads\n\n## Active Threads\n### Kurulum\n```npm test``` ile dene\n\n'
                               '### Yayın\n- eski adım\n\n## Closed Threads\n', encoding='utf-8')
            sync = SyncEngine(vault, state)
            sync.sync()
            run_checkpoint(sync, vault, state, {'threads': [{'heading': 'Yayın', 'next_step': 'yeni adım'}]},
                           harness='claude', session='123456789012345678901234')
            text = threads.read_text(encoding='utf-8')
            self.assertEqual(text.count('### Yayın\n'), 1, text)
            self.assertIn('### Yayın\n- eski adım\n- yeni adım\n', text)


class RealFenceTest(unittest.TestCase):
    def test_example_stays_hidden_until_a_bare_closer(self):
        for opener, not_closer, closer in FENCES:
            with self.subTest(opener=opener, not_closer=not_closer):
                example = f'{opener}\n{not_closer}\n## Örnek\n- örnek kural\n[[ornek-not]]\n{closer}\n'
                text = f'## Bir\n{example}## İki\n- kural\n[[yok-not]]\n'
                live = text.index('## İki')
                self.assertEqual([row['file_target'] for row in lint.extract_wikilinks(text)], ['yok-not'])
                self.assertEqual(references._blank_code(text),
                                 '## Bir\n' + '\n' * example.count('\n') + text[live:])
                self.assertEqual([head for head, _, _ in passage.split_blocks(text)], ['Bir', 'İki'])
                self.assertEqual(companion.headings(text, 2), [0, live])
                self.assertEqual(companion.rule_starts(text), [text.index('- kural\n[[yok')])
                self.assertEqual(list(notes._rule_lines(text)), ['- kural'])


if __name__ == '__main__':
    unittest.main()
