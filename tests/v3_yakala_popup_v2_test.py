"""Popup v2: which sources are offered and chosen, how their cards are drawn, and what is saved; no desktop or network."""
import contextlib
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_yakala as y
import v3_yakala_pano_test as pano
from v3_yakala_window_helpers import seen


PAGE = 'https://example.org/page'
HOVER = 'https://example.org/link'
QUOTE = 'https://example.org/quote'
CLIP = 'https://example.org/copied'


class SourcePolicyTest(unittest.TestCase):
    def test_all_urls_are_independent_and_priority_survives_input_order(self):
        sources = y.windows_sources(dict(url=PAGE, url_imlec=HOVER, url_alinti=QUOTE), CLIP, True)
        for key in ('p', 'a', 's'):
            y._source_toggle(sources, next(s for s in sources if s['key'] == key))
        sources.reverse()
        for expected, extras, key in ((HOVER, [PAGE, QUOTE, CLIP], 'i'),
                                      (PAGE, [QUOTE, CLIP], 's'), (QUOTE, [CLIP], 'a'), (CLIP, [], 'p')):
            arguments = y._source_arguments(sources)
            self.assertEqual((arguments['url'], arguments['extra_urls']), (expected, extras))
            y._source_toggle(sources, next(s for s in sources if s['key'] == key))
        self.assertIsNone(y._source_arguments(sources)['url'])

    def test_quote_and_clipboard_use_the_existing_page_identity(self):
        for field in ('url', 'url_imlec'):
            for original, alias in ((PAGE, 'http://www.example.org/page/#section'),
                                    ('https://youtu.be/abc', 'https://youtube.com/watch?v=abc')):
                with self.subTest(field=field, original=original):
                    sources = y.windows_sources({field: original, 'url_alinti': alias}, alias, True)
                    self.assertEqual(len(sources), 1)
                    self.assertTrue(sources[0]['clipboard'])
                    self.assertTrue(sources[0]['on'])

    def test_stale_text_is_absent_fresh_text_is_off_next_to_a_page(self):
        for context in ({}, {'url': PAGE}):
            self.assertFalse(any(s['kind'] == 'text' for s in y.windows_sources(context, 'old', False)))
            sources = y.windows_sources(context, 'fresh', True)
            text = next(s for s in sources if s['key'] == 'm')
            self.assertEqual(text['on'], not context)

    def test_window_picture_is_off_even_with_files_and_links(self):
        sources = y.windows_sources(dict(url=PAGE, dosyalar=['document.txt']), '', False,
                                    shot=dict(path='window.png', width=2, height=2))
        self.assertFalse(next(s for s in sources if s['key'] == 'w')['on'])
        self.assertEqual(y._source_arguments(sources)['files'], ['document.txt'])

    def test_many_files_do_not_create_invalid_multi_digit_key_bindings(self):
        sources = y.windows_sources({'dosyalar': [f'{i}.txt' for i in range(20)]}, '', False)
        self.assertEqual([s['key'] for s in sources[:9]], list('123456789'))
        self.assertTrue(all(not s['key'] for s in sources[9:]))
        self.assertEqual(len(y._source_arguments(sources)['files']), 20)

    def test_shortcuts_normalize_caps_turkish_i_and_ignore_altgr(self):
        with patch.object(y, 'os', seen(os, name='nt')):
            for key in 'ISAPMGW123':
                event = types.SimpleNamespace(keysym=key, keycode=ord(key), state=0x20003)
                self.assertEqual(y._source_shortcut(event), key.lower())
            for keysym in ('ı', 'İ', 'Iabovedot', 'idotless'):
                self.assertEqual(y._source_shortcut(types.SimpleNamespace(keysym=keysym, keycode=73, state=0)), 'i')
            self.assertEqual(y._source_shortcut(types.SimpleNamespace(keysym='a', keycode=65, state=0x20004)), '')
        for keysym in ('ı', 'İ', 'Iabovedot', 'idotless'):
            self.assertEqual(y._source_shortcut(types.SimpleNamespace(keysym=keysym, keycode=0, state=0)), 'i')

    def test_tiles_bind_the_note_field_and_the_whole_surface(self):
        sources = y.windows_sources({'url': PAGE, 'url_alinti': QUOTE}, '', False)
        _root, canvas, entry = pano.draw_cards(sources)
        self.assertIn('<Alt-KeyPress>', entry.handlers)
        event = types.SimpleNamespace(keysym='a', keycode=0, state=0)
        self.assertEqual(entry.handlers['<Alt-KeyPress>'](event), 'break')
        self.assertTrue(all(s['on'] for s in sources))
        fills = [item.get('fill') for item in canvas.items.values()]
        self.assertIn(y.PALETTE['selected'], fills)
        # A tile background has the same click handler as its text.
        background = next(i for i, item in canvas.items.items() if item.get('fill') == y.PALETTE['selected'])
        canvas.clicks[background, '<Button-1>']()
        self.assertFalse(sources[0]['on'])
        self.assertTrue(sources[1]['on'])

    def test_popup_bounds_fit_small_and_negative_origin_monitors(self):
        for work in ((0, 0, 480, 320), (-1280, -720, 0, 0), (0, 0, 3840, 2160)):
            width, height = y._popup_bounds(work)
            x, top = y._popup_position(work, width, height)
            self.assertGreaterEqual(x, work[0])
            self.assertGreaterEqual(top, work[1])
            self.assertLessEqual(x + width, work[2])
            self.assertLessEqual(top + height, work[3])


class BrowserSourceChoicesTest(unittest.TestCase):
    def context(self, **extra):
        return dict(url=PAGE, url_imlec=HOVER, baslik='Page', baslik_imlec='Link', **extra)

    def test_hover_page_and_clipboard_remain_separate_selectable_sources(self):
        choices = y._browser_source_choices(self.context(), CLIP)
        self.assertEqual([(c['key'], c['on']) for c in choices], [('i', True), ('s', False), ('p', False)])
        self.assertEqual(y._source_arguments(choices)['title'], 'Link')
        for key, expected, count in (('s', HOVER, 2), ('p', HOVER, 3), ('i', PAGE, 2)):
            y._source_toggle(choices, next(c for c in choices if c['key'] == key))
            self.assertEqual(y._source_arguments(choices)['url'], expected)
            self.assertEqual(sum(c['on'] for c in choices), count)
        self.assertTrue(all(c['label'].isascii() for c in choices))

    def test_text_and_image_are_off_until_explicitly_selected(self):
        picture = dict(path='/tmp/copied.png', width=2, height=2)
        choices = y._browser_source_choices(self.context(), 'copied text', picture, fresh=True)
        self.assertEqual(y._source_arguments(choices), dict(url=HOVER, title='Link', text=None, files=[], extra_urls=[]))
        for key in ('m', 'g'):
            y._source_toggle(choices, next(c for c in choices if c['key'] == key))
        self.assertEqual(y._source_arguments(choices),
                         dict(url=HOVER, title='Link', text='copied text', files=['/tmp/copied.png'], extra_urls=[]))

    def test_unknown_clipboard_age_does_not_offer_a_text_tile(self):
        choices = y._browser_source_choices(self.context(), 'old text')
        self.assertFalse(any(c['kind'] == 'text' for c in choices))

    def test_quote_can_join_the_browser_sources_and_duplicates_are_hidden(self):
        choices = y._browser_source_choices(self.context(url_alinti=QUOTE))
        y._source_toggle(choices, next(c for c in choices if c['key'] == 'a'))
        self.assertEqual(y._source_arguments(choices)['extra_urls'], [QUOTE])
        choices = y._browser_source_choices(self.context(url_alinti=PAGE))
        self.assertFalse(any(c['key'] == 'a' for c in choices))

    def test_copied_page_is_not_duplicated_and_hover_still_leads(self):
        choices = y._browser_source_choices(self.context(), PAGE)
        self.assertEqual(len(choices), 2)
        self.assertEqual(y._source_arguments(choices)['url'], HOVER)

    def test_ordinary_preview_and_copied_files_keep_the_existing_flow(self):
        for context in ({}, {'url': PAGE}, {'url': PAGE, 'url_imlec': PAGE},
                        {'url_imlec': HOVER}, self.context(dosyalar=['/tmp/file.txt'])):
            with self.subTest(context=context):
                self.assertIsNone(y._browser_source_choices(context, CLIP))

    def test_missing_scheme_private_and_unsafe_urls_never_become_choices(self):
        for value in ('example.org/path', 'http://127.0.0.1/', 'javascript:alert(1)',
                      'https://user:pass@example.org/', 'https://example.org/\nlink', None, 5):
            for field in ('url', 'url_imlec'):
                with self.subTest(value=value, field=field):
                    context = self.context()
                    context[field] = value
                    self.assertIsNone(y._browser_source_choices(context))

    def test_deselecting_browser_sources_saves_no_invisible_default_url(self):
        choices = y._browser_source_choices(self.context())
        y._source_toggle(choices, choices[0])
        self.assertEqual(y._source_arguments(choices), dict(url=None, title=None, text=None, files=[], extra_urls=[]))


class SourceListGeometryTest(unittest.TestCase):
    def test_every_card_edge_is_inside_the_list_canvas(self):
        # A Tk canvas of height H shows rows 0..H-1. Cards are drawn from y=1, so the last card's bottom
        # outline lies on row 1 + content; it must stay below the viewport's last visible row.
        for count in range(1, 9):
            for room in (40, 120, 260, 480):
                with self.subTest(count=count, room=room):
                    height, gap = y._source_row_layout(count, room)
                    content = (height + gap) * count - gap
                    viewport, scroll = y._source_list_heights(content, room)
                    self.assertGreaterEqual(scroll - 1, 1 + content)
                    if content <= room:  # nothing scrolls: the whole list, both edges included, is on screen
                        self.assertGreaterEqual(viewport - 1, 1 + content)
                        self.assertEqual(viewport, scroll)
                    else:
                        self.assertLess(viewport, scroll)


class CheckGlyphFontTest(unittest.TestCase):
    def test_prefers_fluent_then_mdl2_and_only_on_windows(self):
        both = {'Segoe UI', 'Segoe Fluent Icons', 'Segoe MDL2 Assets'}
        self.assertEqual(y._check_glyph_font(both, windows=True), 'Segoe Fluent Icons')
        self.assertEqual(y._check_glyph_font({'Segoe MDL2 Assets'}, windows=True), 'Segoe MDL2 Assets')
        self.assertIsNone(y._check_glyph_font({'Segoe UI'}, windows=True))
        self.assertIsNone(y._check_glyph_font(both, windows=False))


def draw(sources, icons):
    with patch.object(y, '_check_glyph_font', side_effect=lambda families: icons if icons in families else None):
        return pano.draw_cards(sources, ('Segoe UI', icons) if icons else ('Segoe UI',))[1]


class CheckBoxDrawingTest(unittest.TestCase):
    def test_icon_font_box_shows_one_filled_glyph_when_on_and_an_outline_when_off(self):
        sources = y.windows_sources({'url': PAGE, 'url_alinti': QUOTE}, '', False)
        canvas = draw(sources, 'Segoe Fluent Icons')
        boxes = {i: item for i, item in canvas.items.items() if item.get('text') in (y.CHECK_BOX, y.CHECK_BOX_CHECKED)}
        self.assertEqual(len(boxes), 2 * len(sources))
        self.assertTrue(all(item['font'] == ('Segoe Fluent Icons', 15) for item in boxes.values()))
        # The page starts selected, the quote does not: exactly one filled box shows, the other an outline.
        shown = [item['text'] for item in boxes.values() if item.get('state', 'normal') != 'hidden']
        self.assertEqual(sorted(shown), sorted([y.CHECK_BOX_CHECKED, y.CHECK_BOX]))
        # The old text tick never shows next to an icon box.
        ticks = [item for item in canvas.items.values() if item.get('text') == '✓']
        self.assertTrue(all(item.get('state') == 'hidden' for item in ticks))
        # A click on the filled box toggles like the rest of the card.
        filled = next(i for i, item in boxes.items() if item['text'] == y.CHECK_BOX_CHECKED and item.get('state') != 'hidden')
        canvas.clicks[filled, '<Button-1>']()
        self.assertFalse(sources[0]['on'])
        self.assertEqual([item['text'] for item in boxes.values() if item.get('state', 'normal') != 'hidden'],
                         [y.CHECK_BOX, y.CHECK_BOX])

    def test_without_the_icon_font_the_polygon_box_and_text_tick_stay(self):
        sources = y.windows_sources({'url': PAGE}, '', False)
        canvas = draw(sources, None)
        self.assertFalse(any(item.get('text') in (y.CHECK_BOX, y.CHECK_BOX_CHECKED) for item in canvas.items.values()))
        ticks = [item for item in canvas.items.values() if item.get('text') == '✓']
        self.assertEqual([item.get('state') for item in ticks], ['normal'])


class CardCompatibilityTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vault = Path(temp.name)

    def recall(self, query):
        """The records a synced store gives for `query` -> (ordinary, private)."""
        import beyin_v3_sync as sync
        state = tempfile.TemporaryDirectory(prefix='popup-state-')
        self.addCleanup(state.cleanup)
        engine = sync.SyncEngine(self.vault, Path(state.name))
        self.addCleanup(engine.store.close)
        self.assertEqual(engine.sync()['status'], 'succeeded')
        return engine.store.retrieve(query)['records'], engine.store.retrieve(query, audience='private')['records']

    def test_url_attachments_keep_the_title_type_and_privacy_on_both_platforms(self):
        source = self.vault / 'private.txt'
        source.write_text('private attachment', encoding='utf-8')
        for platform in ('nt', 'posix'):
            url = PAGE + '/' + platform
            # Only the card writer is under test; the commit lock's OS primitive belongs to the host.
            with patch.object(y, 'os', seen(os, name=platform)), \
                    patch.object(y, '_WindowsCommitLock', lambda _vault: contextlib.nullcontext()):
                saved = y.capture(self.vault, url=url, files=[source])
                y.capture(self.vault, url=url, files=[source])
            card = y.find_card(self.vault, saved['id'])
            self.assertEqual(card['meta']['baslik'], url)
            self.assertEqual(card['meta']['kaynak_turu'], 'makale')
            self.assertEqual(card['meta']['visibility'], 'private')
            self.assertEqual(card['body'].count('[['), 2)

    def test_optional_list_roundtrips_and_old_cards_keep_their_shape(self):
        old = y.capture(self.vault, url=PAGE)
        self.assertNotIn('ek_urller', y.find_card(self.vault, old['id'])['meta'])
        saved = y.capture(self.vault, url=HOVER, extra_urls=[PAGE, QUOTE, PAGE, HOVER])
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(card['meta']['url'], HOVER)
        self.assertEqual(card['meta']['ek_urller'], [PAGE, QUOTE])
        self.assertIn('## Ek bağlantılar\n\n- ' + PAGE + '\n- ' + QUOTE, card['body'])
        self.assertEqual(len(y.cards(self.vault)), 2)
        with patch.object(y, 'tools', return_value={}), \
                patch.object(y, 'extract', return_value=('captured text', 'test', None)):
            result = y.process(self.vault, [saved['id']])['kartlar'][0]
        self.assertEqual(result['url'], HOVER)
        self.assertEqual(result['ek_urller'], [PAGE, QUOTE])
        self.assertEqual(y.find_card(self.vault, saved['id'])['meta']['ek_urller'], [PAGE, QUOTE])
        y.finish(self.vault, saved['id'], summary='ok')
        self.assertEqual(y.find_card(self.vault, saved['id'])['meta']['ek_urller'], [PAGE, QUOTE])

    def test_recapture_merges_links_instead_of_losing_previous_attachments(self):
        saved = y.capture(self.vault, url=PAGE, extra_urls=[QUOTE])
        again = y.capture(self.vault, url=PAGE, extra_urls=[CLIP, QUOTE])
        self.assertEqual(saved['id'], again['id'])
        y.capture(self.vault, url=PAGE, why='only note')
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(card['meta']['ek_urller'], [QUOTE, CLIP])
        self.assertEqual(card['body'].count('## Ek bağlantılar'), 1)
        self.assertEqual(card['body'].count('- ' + QUOTE), 1)
        self.assertEqual(card['body'].count('- ' + CLIP), 1)

    def test_listing_pending_and_triage_accept_the_optional_field(self):
        import beyin_v3_triage as triage
        saved = y.capture(self.vault, url=PAGE, extra_urls=[QUOTE])
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(y.pending(self.vault), 1)
        self.assertEqual(y.listing(self.vault)['kartlar'][0]['url'], PAGE)
        front = triage._front_values(card['path'].read_text(encoding='utf-8'), ('tur', 'durum', 'visibility'))
        self.assertEqual(front, dict(tur='yakala', durum='bekliyor', visibility='internal'))
        self.assertEqual(triage.scan_inbox(self.vault, y.now().timestamp())['count'], 1)
        y.finish(self.vault, saved['id'], summary='ok')
        self.assertEqual(y.pending(self.vault), 0)
        self.assertEqual(triage.scan_inbox(self.vault, y.now().timestamp())['count'], 0)

    def test_extra_url_security_checks_happen_before_any_card_or_file_is_written(self):
        # A local address is kept as a never-fetched reference (#486); these are refused outright.
        for unsafe in ('http://0x7f.1/private', 'file:///secret', 'https://user:pass@example.org/', '-option'):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                y.capture(self.vault, url=PAGE, extra_urls=[unsafe])
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_secondary_mail_url_keeps_the_whole_card_private(self):
        import beyin_v3_triage as triage
        mailbox = 'https://mail.google.com/mail/u/0/#inbox/synthetic-thread'
        sources = y.windows_sources({'url_imlec': PAGE, 'url': mailbox}, '', False)
        y._source_toggle(sources, next(source for source in sources if source['key'] == 's'))
        saved = y.capture(self.vault, why='Synthetic secondary mail privacy canary',
                          **y._source_arguments(sources))
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(card['meta']['url'], PAGE)
        self.assertEqual(card['meta']['kaynak_turu'], 'makale')
        self.assertEqual(card['meta']['ek_urller'], [mailbox])
        self.assertEqual(card['meta']['visibility'], 'private')
        self.assertFalse(triage._scan_allowed(card['path'], self.vault, frozenset()))
        ordinary, private = self.recall('secondary mail privacy canary')
        self.assertEqual((ordinary, len(private)), ([], 1))

    def test_a_second_gmail_message_gets_its_own_waiting_card(self):
        inbox = 'https://mail.google.com/mail/u/0/#inbox/'
        first = y.capture(self.vault, url=inbox + 'FMfcgzQXKWdJbXqLA', title='Birinci konu')
        y.finish(self.vault, first['id'])
        second = y.capture(self.vault, url=inbox + 'FMfcgzQXKWdJbXqLB', title='İkinci konu')
        self.assertEqual(second['status'], 'yakalandi')
        meta = y.find_card(self.vault, second['id'])['meta']
        self.assertEqual((meta['url'], meta['baslik'], meta['durum']), (inbox + 'FMfcgzQXKWdJbXqLB', 'İkinci konu', 'bekliyor'))
        again = y.capture(self.vault, url=inbox + 'FMfcgzQXKWdJbXqLB', why='Aynı mail')
        self.assertEqual((again['status'], again['id']), ('mevcut_karta_eklendi', second['id']))
        self.assertEqual(len(y.cards(self.vault)), 2)

    def test_mail_at_other_providers_is_private_and_never_fetched(self):
        addresses = ('https://outlook.office365.com/mail/inbox/id/A', 'https://outlook.cloud.microsoft/mail/inbox/id/A',
                     'https://mail.yahoo.com/d/folders/1/messages/2', 'https://mail.yandex.com.tr/?uid=1#message/3',
                     'https://www.icloud.com/mail/')
        for address in addresses:
            with self.subTest(address=address):
                saved = y.capture(self.vault, url=address, title='Sentetik biyopsi konusu')
                card = y.find_card(self.vault, saved['id'])
                self.assertEqual((card['meta']['kaynak_turu'], card['meta']['visibility']), ('mail', 'private'))
                with patch.object(y, '_safe_network_url', side_effect=AssertionError('ag')):
                    text, method, note = y.extract(self.vault, card, {})
                self.assertEqual((text, method), (None, None))
                self.assertIn('Mail', note)
        ordinary, private = self.recall('sentetik biyopsi konusu')
        self.assertEqual(ordinary, [])
        self.assertTrue(private)

    def test_a_waiting_mail_card_from_an_older_release_is_not_fetched(self):
        with patch.object(y, 'kind_of', return_value='makale'):  # the card says so in `kaynak_turu`
            saved = y.capture(self.vault, url='https://outlook.office365.com/mail/inbox/id/A')
        with patch.object(y, '_safe_network_url', side_effect=AssertionError('ag')):
            text, _, note = y.extract(self.vault, y.find_card(self.vault, saved['id']), {})
        self.assertIsNone(text)
        self.assertIn('Mail', note)

    def test_a_trailing_dot_in_the_host_does_not_make_mail_an_ordinary_page(self):
        for host in ('mail.google.com.', 'OUTLOOK.office365.com.', 'mail.yandex.com.tr.'):
            self.assertEqual(y.kind_of('https://' + host + '/mail/#inbox/A'), 'mail', host)
        self.assertEqual(y.kind_of('https://mail.google.com.example.org/'), 'makale')

    def test_a_mail_card_from_an_older_release_turns_private_when_captured_again(self):
        address = 'https://outlook.office365.com/mail/inbox/id/A'
        with patch.object(y, 'kind_of', return_value='makale'):  # an older release did not know the host
            saved = y.capture(self.vault, url=address)
        self.assertEqual(y.find_card(self.vault, saved['id'])['meta']['visibility'], 'internal')
        self.assertEqual(y.capture(self.vault, url=address, why='Yine')['id'], saved['id'])
        self.assertEqual(y.find_card(self.vault, saved['id'])['meta']['visibility'], 'private')

    def test_adding_a_mail_url_to_an_existing_card_upgrades_privacy(self):
        import beyin_v3_triage as triage
        saved = y.capture(self.vault, url=PAGE)
        self.assertEqual(y.find_card(self.vault, saved['id'])['meta']['visibility'], 'internal')
        mailbox = 'https://outlook.office.com/mail/inbox/id/synthetic-thread'
        again = y.capture(self.vault, url=PAGE, extra_urls=[mailbox])
        self.assertEqual(again['id'], saved['id'])
        # Later recaptures must never downgrade the existing private card.
        y.capture(self.vault, url=PAGE, extra_urls=[QUOTE])
        with patch.object(y, 'tools', return_value={}), \
                patch.object(y, 'extract', return_value=('Synthetic public page', 'test', None)):
            y.process(self.vault, [saved['id']])
        card = y.find_card(self.vault, saved['id'])
        self.assertEqual(card['meta']['ek_urller'], [mailbox, QUOTE])
        self.assertEqual(card['meta']['visibility'], 'private')
        self.assertFalse(triage._scan_allowed(card['path'], self.vault, frozenset()))


if __name__ == '__main__':
    unittest.main()
