"""Popup choices, persisted links and privacy after indexing."""
import contextlib
import os
import types
import unittest
from unittest.mock import patch

from v3_yakala_helpers import YakalaCase, yakala as y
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

    def test_aliases_collapse_without_changing_default(self):
        for url, alias in ((PAGE, 'http://www.example.org/page/#section'),
                           ('https://youtu.be/abc', 'https://youtube.com/watch?v=abc')):
            for field in ('url', 'url_imlec'):
                source, = y.windows_sources({field: url, 'url_alinti': alias}, alias, True)
                self.assertTrue(source['clipboard'] and source['on'])

    def test_files_do_not_select_the_window_or_create_multidigit_shortcuts(self):
        files = [f'{i}.txt' for i in range(20)]
        sources = y.windows_sources(dict(url=PAGE, dosyalar=files), '', False, shot=dict(path='window.png', width=2, height=2))
        self.assertEqual(y._source_arguments(sources)['files'], files)
        self.assertEqual([s['key'] for s in sources if (s['key'] or '').isdigit()], list('123456789'))

    def test_turkish_i_and_altgr(self):
        for key in ('ı', 'İ', 'Iabovedot', 'idotless'):
            self.assertEqual(y._source_shortcut(types.SimpleNamespace(keysym=key, keycode=0)), 'i')
        with patch.object(y, 'os', seen(os, name='nt')):
            event = types.SimpleNamespace(keysym='a', keycode=65, state=0x20004)
            self.assertEqual(y._source_shortcut(event), '')

    def test_tiles_bind_the_note_field_and_the_whole_surface(self):
        sources = y.windows_sources({'url': PAGE, 'url_alinti': QUOTE}, '', False)
        with patch.object(y, 'os', seen(os, name='nt')):
            self.assertEqual(y._check_glyph_font({'Segoe MDL2 Assets'}), 'Segoe MDL2 Assets')
            _, canvas, entry = pano.draw_cards(sources, ('Segoe Fluent Icons',))
        event = types.SimpleNamespace(keysym='a', keycode=0, state=0)
        self.assertEqual(entry.handlers['<Alt-KeyPress>'](event), 'break')
        self.assertTrue(all(s['on'] for s in sources))
        background = next(i for i, item in canvas.items.items() if item.get('fill') == y.PALETTE['selected'])
        canvas.clicks[background, '<Button-1>']()
        self.assertEqual([s['on'] for s in sources], [False, True])
        boxes = [item['text'] for item in canvas.items.values() if item.get('text') in (y.CHECK_BOX, y.CHECK_BOX_CHECKED)
                 and item.get('state') != 'hidden']
        self.assertCountEqual(boxes, [y.CHECK_BOX, y.CHECK_BOX_CHECKED])

    def test_browser_selection_is_explicit_and_has_no_hidden_default(self):
        context = dict(url=PAGE, url_imlec=HOVER, baslik='Page', baslik_imlec='Link')
        picture = dict(path='/tmp/copied.png', width=2, height=2)
        choices = y._browser_source_choices(context, 'copied text', picture, fresh=True)
        self.assertEqual(y._source_arguments(choices), dict(url=HOVER, title='Link', text=None, files=[], extra_urls=[]))
        y._source_toggle(choices, choices[0])
        self.assertEqual(y._source_arguments(choices), dict(url=None, title=None, text=None, files=[], extra_urls=[]))
        for key in ('m', 'g'):
            y._source_toggle(choices, next(c for c in choices if c['key'] == key))
        self.assertEqual(y._source_arguments(choices), dict(url=None, title=None, text='copied text',
                                                           files=[picture['path']], extra_urls=[]))
        choices = y._browser_source_choices(dict(context, url_alinti=QUOTE), CLIP)
        self.assertEqual([c['value'] for c in choices if not c['on']], [PAGE, QUOTE, CLIP])
        self.assertIsNone(y._browser_source_choices(dict(context, url_imlec=PAGE)))
        choices = y._browser_source_choices(context, 'old text')
        self.assertFalse(any(c['kind'] == 'text' for c in choices))
        self.assertIsNone(y._browser_source_choices(dict(context, dosyalar=['/tmp/file.txt']), CLIP))

    def test_missing_scheme_private_and_unsafe_urls_never_become_choices(self):
        for value in ('example.org/path', 'http://127.0.0.1/', 'javascript:alert(1)',
                      'https://user:pass@example.org/', 'https://example.org/\nlink', None, 5):
            for field in ('url', 'url_imlec'):
                with self.subTest(value=value, field=field):
                    context = dict(url=PAGE, url_imlec=HOVER)
                    context[field] = value
                    self.assertIsNone(y._browser_source_choices(context))

class CardCompatibilityTest(YakalaCase):
    def recall(self, query):
        import beyin_v3_sync as sync
        engine = sync.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        self.assertEqual(engine.sync()['status'], 'succeeded')
        return engine.store.retrieve(query)['records'], engine.store.retrieve(query, audience='private')['records']

    def test_url_attachments_keep_the_title_type_and_privacy_on_both_platforms(self):
        source = self.file('private.txt', 'private attachment')
        for platform in ('nt', 'posix'):
            url = PAGE + '/' + platform
            with patch.object(y, 'os', seen(os, name=platform)), \
                    patch.object(y, '_WindowsCommitLock', lambda _vault: contextlib.nullcontext()):
                saved = y.capture(self.vault, url=url, files=[source])
                y.capture(self.vault, url=url, files=[source])
            card = y.find_card(self.vault, saved['id'])
            self.assertEqual((card['meta']['baslik'], card['meta']['kaynak_turu']), (url, 'makale'))
            self.assertEqual(card['meta']['visibility'], 'private')
            self.assertEqual(card['body'].count('[['), 2)
            self.assertEqual((card['path'].parent / 'dosyalar/private.txt').read_bytes(), source.read_bytes())
        saved = y.capture(self.vault, url=PAGE)
        y.capture(self.vault, url=PAGE, files=[source])
        self.assertEqual(y.find_card(self.vault, saved['id'])['meta']['visibility'], 'private')

    def test_extra_links_survive_recapture_processing_and_finish(self):
        import beyin_v3_triage as triage
        saved = y.capture(self.vault, url=PAGE, extra_urls=[QUOTE, PAGE, QUOTE])
        key = saved['id']
        self.assertEqual(y.capture(self.vault, url=PAGE, extra_urls=[CLIP, QUOTE])['id'], key)
        y.capture(self.vault, url=PAGE, why='only note')
        card = y.find_card(self.vault, key)
        self.assertIn('## Ek bağlantılar\n\n- ' + QUOTE + '\n- ' + CLIP, card['body'])
        for part in ('## Ek bağlantılar', QUOTE, CLIP):
            self.assertEqual(card['body'].count(part), 1)
        self.assertEqual((y.pending(self.vault), y.listing(self.vault)['kartlar'][0]['url']), (1, PAGE))
        self.assertEqual(triage.scan_inbox(self.vault, y.now().timestamp())['count'], 1)
        with patch.object(y, 'extract', return_value=('captured text', 'test', None)):
            result, _ = self.isle(key)
        self.assertEqual((result['url'], result['ek_urller']), (PAGE, [QUOTE, CLIP]))
        y.finish(self.vault, key, summary='ok')
        self.assertEqual(y.find_card(self.vault, key)['meta']['ek_urller'], [QUOTE, CLIP])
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
        front = triage._front_values(card['path'].read_text(encoding='utf-8'), ('visibility',))
        self.assertEqual(front['visibility'], 'private')
        self.assertFalse(triage._scan_allowed(card['path'], self.vault, frozenset()))
        ordinary, private = self.recall('secondary mail privacy canary')
        self.assertEqual((ordinary, len(private)), ([], 1))

    def test_mail_at_other_providers_is_private_and_never_fetched(self):
        addresses = ('https://outlook.office365.com/mail/inbox/id/A', 'https://outlook.cloud.microsoft/mail/inbox/id/A',
                     'https://mail.yahoo.com/d/folders/1/messages/2', 'https://mail.yandex.com.tr/?uid=1#message/3',
                     'https://www.icloud.com/mail/', 'https://www.icloud.com/mail', 'https://mail.yandex.ru/#inbox')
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

    def test_a_trailing_dot_in_the_host_does_not_make_mail_an_ordinary_page(self):
        for host in ('mail.google.com.', 'OUTLOOK.office365.com.', 'mail.yandex.com.tr.'):
            self.assertEqual(y.kind_of('https://' + host + '/mail/#inbox/A'), 'mail', host)
        self.assertEqual(y.kind_of('https://mail.google.com.example.org/'), 'makale')

    def test_a_mail_card_from_an_older_release_turns_private_when_captured_again(self):
        address = 'https://outlook.office365.com/mail/inbox/id/A'
        with patch.object(y, 'kind_of', return_value='makale'):  # an older release did not know the host
            saved = y.capture(self.vault, url=address)
        self.assertEqual(y.find_card(self.vault, saved['id'])['meta']['visibility'], 'internal')
        with patch.object(y, '_safe_network_url', side_effect=AssertionError('ag')):
            text, _, note = y.extract(self.vault, y.find_card(self.vault, saved['id']), {})
        self.assertIsNone(text)
        self.assertIn('Mail', note)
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
