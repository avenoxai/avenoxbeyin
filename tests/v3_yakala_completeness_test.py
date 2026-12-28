"""#600: conservative missing-section warnings, using only synthetic sources."""
import io
from email.message import Message
import json
import time
from unittest.mock import Mock, patch

from v3_yakala_agent_fetch_test import BUDGET, LIMIT, drip, loopback
from v3_yakala_helpers import NO_TOOLS, YakalaCase, approved_test_state, internet, yakala as y

HEADINGS = [f'How does synthetic topic {number} work?' for number in range(10)]
WORDS = 'This is a synthetic explanation of the captured topic. ' * 5

def source(headings=HEADINGS, tag='main'):
    return f'<html><{tag}>' + ''.join(f'<section><h3>{title}</h3><p>{WORDS}</p></section>'
                                    for title in headings) + f'</{tag}></html>'

def extracted(headings=HEADINGS):
    return '\n\n'.join(f'### {title}\n\n{WORDS}' for title in headings).strip()

class CompletenessTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.saved = y.capture(self.vault, url='https://example.com/article')
        self.found = dict(NO_TOOLS, npx='fixture-npx')
        self.opener = Mock()
        self.start(patch.object(y, '_safe_network_url', side_effect=lambda url: url))

    def run_capture(self, html, markdown, *, error=None, content_type='text/html; charset=utf-8'):
        response = io.BytesIO(html.encode())
        response.headers = Message()
        response.headers['Content-Type'] = content_type
        self.opener.reset_mock()
        self.opener.open.return_value = response
        self.opener.open.side_effect = error
        with patch.object(y, '_run', return_value=(0, json.dumps({'content': markdown}), '')), \
                patch.object(y, '_public_opener', return_value=self.opener):
            entry, raw = self.isle(self.saved['id'], self.found, state=approved_test_state(self))
        return entry, y.find_card(self.vault, self.saved['id'])['meta'], raw

    def test_missing_sections_warn_until_a_verified_retry_without_appending_source(self):
        text = extracted(HEADINGS[:6])
        entry, meta, raw = self.run_capture(source(), text)
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'defuddle'))
        self.assertIn('uyari', meta)
        self.assertEqual(meta['uyari'], entry['not'])
        for item in ('10', '4', 'eksik olabilir'):
            self.assertIn(item, entry['not'])
        self.assertIn(entry['not'], y.human({'kartlar': [entry]}, 'isle'))
        self.assertIn(text, raw)
        self.assertNotIn(HEADINGS[-1], raw)
        self.opener.open.assert_called_once()

        partial = source(HEADINGS[:6]) + '<!--' + 'x' * 5_000_000
        for html, error in ((partial, None), ('', OSError('offline')), ('<html>no comparable structure</html>', None)):
            with self.subTest(error=error):
                entry, current, raw = self.run_capture(html, extracted(), error=error)
                self.assertEqual((entry['durum'], current['uyari']), ('cikarildi', meta['uyari']))
                self.assertEqual(entry['not'], current['uyari'])
                self.assertIn(extracted(), raw)
        entry, meta, _ = self.run_capture(source(), extracted())
        self.assertNotIn('uyari', meta)
        self.assertNotIn('not', entry)

    def test_optional_fetch_or_parser_failures_keep_the_page_without_new_warning(self):
        # html.parser on malformed declarations varies with Python version.
        for error in (OSError(), None, AssertionError(), NotImplementedError(), RecursionError()):
            offline = isinstance(error, OSError)
            with self.subTest(error=error), patch.object(y, '_completeness_check', side_effect=error):
                text = extracted(HEADINGS[:6])
                entry, meta, raw = self.run_capture(source(), text, error=error if offline else None,
                                                     content_type='text/html' if error else 'application/json')
                self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'defuddle'))
                self.assertNotIn('uyari', meta)
                self.assertIn(text, raw)
                self.opener.open.assert_called_once()

    def test_failed_defuddle_reuses_single_stdlib_fetch(self):
        entry, _, raw = self.run_capture(source(), '')
        self.assertEqual(entry['yontem'], 'http')
        self.assertIn(HEADINGS[-1], raw)
        self.opener.open.assert_called_once()

    def test_markdown_spelling_preserves_headings(self):
        for html, markdown in [('List&lt;T&gt;', '``List<T>``'), ('[a](b)', '`[a](b)`'),
                               ('&lt;canvas&gt;', r'\<canvas\>'), ('[tag]', r'\[tag\]'),
                               ('https://x.example/', '<https://x.example/>'), ('a<br>b', 'a b')]:
            def titles(word):
                return HEADINGS[:3] + [f'How to use {word} in part {n}' for n in range(3)]
            with self.subTest(html=html):
                self.assertEqual(y._completeness_check(source(titles(html)), extracted(titles(markdown))),
                                 {'uyari': None})

    def test_threshold_requires_both_count_and_fraction_and_matching_context(self):
        titles = [f'How does synthetic topic {number} work?' for number in range(13)]
        for total, retained, warns in ((12, 9, True), (13, 10, False), (6, 3, True), (6, 2, False)):
            with self.subTest(total=total, retained=retained):
                check = y._completeness_check(source(titles[:total]), extracted(titles[:retained]))
                self.assertEqual(bool(check.get('uyari')), warns)

    def test_ambiguous_structure_raw_text_and_spent_budgets_are_unknown_not_complete(self):
        main, article = source(HEADINGS[:3]), source(HEADINGS[:6], 'article')
        for html, headings in (
                (main + article, HEADINGS[:3]), (article + main, HEADINGS[:3]),
                *((main.replace('</main>', f'<{tag}>' + source(HEADINGS[3:6], 'div') + f'</{tag}></main>'), HEADINGS[:3])
                  for tag in ('textarea', 'xmp', 'iframe', 'title')),
                ('<div>' * 257 + source() + '</div>' * 257, HEADINGS),
                (source([f'Synthetic heading number {n}' for n in range(513)]), HEADINGS),
                (source(HEADINGS * 205), HEADINGS), ('<main><h3>Unclosed source heading', HEADINGS)):
            with self.subTest(html=html[:20] + html[-60:]):
                self.assertEqual(y._completeness_check(html, extracted(headings)), {})

    def test_revalidation_failure_preserves_extraction_and_never_opens_socket(self):
        card = y.find_card(self.vault, self.saved['id'])
        with patch.object(y, 'via_defuddle', return_value=extracted(HEADINGS[:6])), \
                patch.object(y, '_safe_network_url', side_effect=[card['meta']['url'], ValueError('private DNS')]), \
                patch.object(y, '_public_opener') as opener:
            text, method, warning = y.extract(self.vault, card, self.found)
        self.assertEqual((text, method, warning), (extracted(HEADINGS[:6]), 'defuddle', None))
        opener.assert_not_called()

    def test_markup_stripping_stays_linear_on_hostile_page_text(self):
        # Unbounded patterns took ~14 s each on these 12k-character lines (quadratic backtracking).
        size = 12_000
        for md in ('[' * size, '`' * 2_000 + 'a' * size, '[a](' * (size // 4), '<' * size, '<a@' * (size // 3)):
            with self.subTest(md=md[:8]):
                started = time.monotonic()
                self.assertEqual(y._completeness_check(source(), extracted(HEADINGS[:6]) + '\n\n' + md)['uyari'][:20],
                                 'Metin eksik olabilir')
                self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(y._completeness_check(source(), 'x' * 5_000_001), {})  # larger than any source it came from

    def test_slow_body_after_redirect_cannot_block_extraction(self):
        seen = []
        def reply(client, stop):
            seen.append(True)
            if len(seen) == 1:
                client.sendall(b'HTTP/1.1 302 Found\r\nLocation: /slow\r\nContent-Length: 0\r\n\r\n')
            else:
                drip(client, stop, b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n')

        dns, dial = internet(loopback(self, reply))
        card = {'meta': {'url': 'http://ornek.example/article'}, 'body': ''}
        info = {}
        with dns, dial, patch('urllib.request.getproxies', return_value={}), \
                patch.object(y, 'CHECK_BUDGET', BUDGET), patch.object(y, 'via_defuddle', return_value=extracted()):
            started = time.monotonic()
            self.assertEqual(y.extract(self.vault, card, self.found, info=info), (extracted(), 'defuddle', None))
            self.assertLess(time.monotonic() - started, LIMIT)
        self.assertEqual(len(seen), 2)
        self.assertNotIn('uyari', info)

    # Defuddle 0.19.4 removes every class token ending in ":hidden", so a Tailwind note box with
    # "empty:hidden" (visible whenever it has content) vanishes even though all headings survive.
    NOTES = ['Keep each question atomic: one decision per question in the evaluator.',
             'If the provider refuses any question the run fails and writes no scores.',
             'Pin a version such as jev-1.13.0 when an evaluation threshold should stay stable.']

    def with_notes(self, headings=HEADINGS, notes=NOTES, cls='text-secondary prose empty:hidden', tag='div'):
        html = source(headings)
        for note in notes:
            html = html.replace('</p></section>', f'</p><{tag} class="{cls}"><p>{note}</p></{tag}></section>', 1)
        return html

    def test_lost_empty_hidden_notes_warn_even_when_every_heading_survives(self):
        self.edit(self.vault / self.saved['path'], uyari='Previous section warning')
        entry, meta, raw = self.run_capture(self.with_notes(), extracted())
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'defuddle'))
        self.assertIn('empty:hidden', meta['uyari'])
        self.assertIn(' 3 metin blogu', meta['uyari'])
        self.assertNotIn('h2/h3', meta['uyari'])
        self.assertEqual(entry['not'], meta['uyari'])
        self.assertIn(extracted(), raw)
        self.assertNotIn(self.NOTES[0], raw)
        md = extracted() + '\n\n' + '\n\n'.join('> **Note:** ' + note.replace('jev-1.13.0', '`jev-1.13.0`')
                                               for note in self.NOTES)
        entry, meta, _ = self.run_capture(self.with_notes(), md)
        self.assertNotIn('uyari', meta)
        self.assertNotIn('not', entry)

    def test_notes_alone_need_same_page_evidence_and_follow_defuddles_class_rule(self):
        few = HEADINGS[:4]
        self.assertIn('empty:hidden', y._completeness_check(self.with_notes(few), extracted(few))['uyari'])
        self.assertEqual(y._completeness_check(self.with_notes(few), extracted(few[:2])), {})  # other page?
        self.assertEqual(y._completeness_check(self.with_notes(few), extracted(['Unrelated heading elsewhere'])), {})
        for cls, tag in (('empty:hidden md:block', 'div'),  # a responsive show class: Defuddle keeps it
                         ('[&:empty]:hidden', 'div'),  # arbitrary variant: Defuddle keeps it
                         ('md:hidden', 'div'),  # viewport copies are often duplicates: not claimed
                         ('Empty:Hidden', 'div'),  # Defuddle compares class tokens case-sensitively
                         ('empty:hidden', 'aside'), ('empty:hidden', 'nav')):  # boilerplate is not compared
            with self.subTest(cls=cls, tag=tag):
                self.assertEqual(y._completeness_check(self.with_notes(cls=cls, tag=tag), extracted()), {'uyari': None})
        short = ['Copy', 'Was this page useful?', 'Edit on GitHub']  # fewer than five words
        self.assertEqual(y._completeness_check(self.with_notes(notes=short), extracted()), {'uyari': None})
        outside = source().replace('</main>', '</main><div class="empty:hidden"><p>' + self.NOTES[0] + '</p></div>')
        self.assertEqual(y._completeness_check(outside, extracted()), {'uyari': None})

    def test_note_blocks_compare_per_paragraph_and_list_item(self):
        items = ''.join(f'<li>{note}</li>' for note in self.NOTES)
        html = source().replace('</main>', f'<div class="empty:hidden"><p>Before you start, read these rules '
                                f'carefully.</p><ol>{items}</ol></div></main>')
        md = extracted() + '\n\nBefore you start, read these rules carefully.\n\n' + '\n'.join(
            f'{n}. {note}' for n, note in enumerate(self.NOTES, 1))
        self.assertEqual(y._completeness_check(html, md), {'uyari': None})  # list numbers do not split a match
        self.assertIn('(empty:hidden) 4 metin blogu', y._completeness_check(html, extracted())['uyari'])
        nested = source().replace('</main>', '<div class="empty:hidden"><p>Keep each <code>question</code> '
                                  'atomic, with <a href="/x">one decision</a> per question.</p></div></main>')
        md = extracted() + '\n\nKeep each `question` atomic, with [one decision](/x) per question.'
        self.assertEqual(y._completeness_check(nested, md), {'uyari': None})

    def test_no_html_check_for_video_clipped_text_or_files(self):
        with patch.object(y, '_public_opener', side_effect=AssertionError('unexpected fetch')), \
                patch.object(y, 'via_youtube', return_value=(WORDS, 'defuddle', None)):
            for args in (dict(text=WORDS), dict(files=[self.file('fixture.txt', WORDS)]),
                         dict(url='https://www.youtube.com/watch?v=fixture')):
                card = y.find_card(self.vault, y.capture(self.vault, **args)['id'])
                self.assertTrue(y.extract(self.vault, card, self.found, info={})[0])
            clipped = y.find_card(self.vault, self.saved['id'])
            clipped['body'] = '## Icerik\n\n' + WORDS
            self.assertEqual(y.extract(self.vault, clipped, self.found, info={})[1], 'web-clipper')
