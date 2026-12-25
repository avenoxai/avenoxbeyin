"""#486: a local or private extra link is kept as a reference; the capture is not cancelled."""
from email.message import Message
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_yakala as yakala  # noqa: E402
from v3_package_helpers import isolate_user_state  # noqa: E402
isolate_user_state(yakala)  # card locks stay out of the real user state root

NO_TOOLS = {key: None for key in ('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg')}


class LocalExtraLinkTest(unittest.TestCase):
    """#486: a local or private extra address never cancels the capture; it keeps the card private."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-ek-')
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name) / 'vault'
        self.vault.mkdir()

    def test_local_extra_links_are_kept_apart_and_never_fetched(self):
        local = ['http://127.0.0.1/doc', 'http://192.168.1.20/wiki/Sayfa', 'http://intranet/rapor',
                 'http://nas.local/paylasim', 'http://[fd00::1]/panel']
        new = yakala.capture(self.vault, url='https://example.com/makale',
                             extra_urls=['https://example.org/kaynak'] + local)
        card = yakala.find_card(self.vault, new['id'])
        self.assertEqual(card['meta']['visibility'], 'private')
        self.assertEqual(card['meta']['ek_urller'], ['https://example.org/kaynak'])
        self.assertEqual(card['meta']['ek_urller_yerel'], local)
        self.assertIn('## Yerel ağ bağlantıları\n\n' + yakala.LOCAL_LINKS_NOTE, card['body'])
        fetched = []

        def fetch(url, *args, **kwargs):
            fetched.append(url)
            return 'Acik makale metni. ' * 20
        # The completeness check performs its own fetch after the mocked extractor.
        # Keep that HTTP boundary offline too, while exercising the real check.
        response = io.BytesIO(('<html><main><p>' + 'Acik makale metni. ' * 20 + '</p></main></html>').encode())
        response.headers = Message()
        response.headers['Content-Type'] = 'text/html; charset=utf-8'
        opener = Mock()
        opener.open.return_value = response
        with patch.object(yakala, '_public_opener', return_value=opener), \
                patch.object(yakala.socket, 'create_connection', side_effect=AssertionError('offline fixture')) as dial, \
                patch.object(yakala, 'tools', return_value=dict(NO_TOOLS, npx='npx')), \
                patch.object(yakala, '_safe_network_url', side_effect=lambda url: url), \
                patch.object(yakala, 'via_defuddle', side_effect=fetch), \
                patch.object(yakala, 'via_stdlib', side_effect=AssertionError('fallback not needed')):
            entry = yakala.process(self.vault, [new['id']])['kartlar'][0]
        self.assertEqual(fetched, ['https://example.com/makale'])
        opener.open.assert_called_once()
        self.assertEqual(opener.open.call_args.args[0].full_url, 'https://example.com/makale')
        dial.assert_not_called()
        self.assertTrue(response.closed)
        self.assertEqual((entry['ek_urller'], entry['ek_urller_yerel']), (['https://example.org/kaynak'], local))
        self.assertIn('`ek_urller_yerel`', yakala.SKILL_MD)

    def test_private_card_stays_out_of_shared_retrieval(self):
        """The privacy promise on real index rows: the card with a local link is found only privately."""
        import beyin_v3_sync as sync
        saved = yakala.capture(self.vault, url='https://example.com/makale', why='Yerel ag kanaryasi sentetik',
                               extra_urls=['http://192.168.1.20/wiki/Sayfa'])
        self.assertEqual(yakala.find_card(self.vault, saved['id'])['meta']['visibility'], 'private')
        state = tempfile.TemporaryDirectory(prefix='yakala-ek-state-')
        self.addCleanup(state.cleanup)
        engine = sync.SyncEngine(self.vault, Path(state.name))
        self.addCleanup(engine.store.close)
        self.assertEqual(engine.sync()['status'], 'succeeded')
        self.assertEqual(engine.store.retrieve('Yerel ag kanaryasi sentetik')['records'], [])
        private = engine.store.retrieve('Yerel ag kanaryasi sentetik', audience='private')['records']
        self.assertEqual(len(private), 1)

    def test_a_local_link_on_a_recapture_makes_the_existing_card_private(self):
        first = yakala.capture(self.vault, url='https://example.com/makale')
        self.assertEqual(yakala.find_card(self.vault, first['id'])['meta']['visibility'], 'internal')
        again = yakala.capture(self.vault, url='https://example.com/makale', why='ikinci bakış',
                               extra_urls=['http://10.1.2.3/ic-belge'])
        card = yakala.find_card(self.vault, again['id'])
        self.assertEqual((again['status'], card['meta']['visibility'], card['meta']['ek_urller_yerel']),
                         ('mevcut_karta_eklendi', 'private', ['http://10.1.2.3/ic-belge']))
        self.assertEqual(card['body'].count('## Yerel ağ bağlantıları'), 1)
        yakala.capture(self.vault, url='https://example.com/makale', extra_urls=['http://10.1.2.4/ikinci'])
        card = yakala.find_card(self.vault, again['id'])
        self.assertEqual(card['meta']['ek_urller_yerel'], ['http://10.1.2.3/ic-belge', 'http://10.1.2.4/ikinci'])
        self.assertEqual(card['body'].count('## Yerel ağ bağlantıları'), 1)

    def test_edited_or_synced_extras_never_block_a_new_capture(self):
        first = yakala.capture(self.vault, url='https://example.com/makale', extra_urls=['https://example.org/a'])
        path = self.vault / first['path']
        for stored in (['https://example.org/a', 'http://192.168.1.5/wiki'], 'https://example.org/a',
                       ['--version', 42, 'file:///etc/passwd', 'https://example.org/a'], {'url': 'x'}):
            meta, body = yakala.read_card(path)
            meta['ek_urller'] = stored
            yakala.write_card(path, meta, body)
            with self.subTest(stored=stored):
                result = yakala.capture(self.vault, url='https://example.com/makale', why='yeni not')
                self.assertEqual(result['status'], 'mevcut_karta_eklendi')
                self.assertIn('yeni not', yakala.find_card(self.vault, first['id'])['body'])
        with patch.object(yakala, 'tools', return_value=NO_TOOLS), \
                patch.object(yakala, 'extract', return_value=(None, None, 'yok')):
            entry = yakala.process(self.vault, [first['id']])['kartlar'][0]
        self.assertNotIn('ek_urller', entry)  # a mapping is no list of addresses: nothing is handed on

    def test_a_hand_edited_local_value_leaves_the_public_list(self):
        """A local address typed into `ek_urller` by hand moves to `ek_urller_yerel` on the next capture:
        3.12.0 (after a rollback) hands every `ek_urller` value to the agent as a link to open."""
        for extra in ([], ['http://10.0.0.1/x']):
            with self.subTest(extra=extra):
                vault = Path(tempfile.mkdtemp(prefix='elle-', dir=self.vault.parent))
                first = yakala.capture(vault, url='https://example.com/makale', extra_urls=['https://example.org/a'])
                path = vault / first['path']
                meta, body = yakala.read_card(path)
                meta['ek_urller'] = ['http://127.0.0.1/elle']
                yakala.write_card(path, meta, body.replace('https://example.org/a', 'http://127.0.0.1/elle'))
                yakala.capture(vault, url='https://example.com/makale', why='ikinci', extra_urls=extra)
                card = yakala.find_card(vault, first['id'])
                self.assertNotIn('ek_urller', card['meta'])
                self.assertEqual(card['meta']['ek_urller_yerel'], ['http://127.0.0.1/elle'] + extra)
                self.assertEqual(card['meta']['visibility'], 'private')
                self.assertNotIn('## Ek bağlantılar', card['body'])
                self.assertEqual(card['body'].count('## ' + yakala.LOCAL_LINKS), 1)
                self.assertIn('## Neden', card['body'])
                self.assertIn('ikinci', card['body'])

    def test_an_edited_url_field_does_not_stop_the_queue(self):
        broken = yakala.capture(self.vault, url='https://example.com/bozuk', extra_urls=['http://10.0.0.9/x'])
        note = yakala.capture(self.vault, text='Bağımsız not')
        path = self.vault / broken['path']
        meta, body = yakala.read_card(path)
        meta['url'] = ['https://example.com/bozuk']
        yakala.write_card(path, meta, body)
        with patch.object(yakala, 'tools', return_value=NO_TOOLS):
            entries = yakala.process(self.vault, [broken['id'], note['id']])['kartlar']
        self.assertEqual([entry['durum'] for entry in entries], ['hata', 'cikarildi'])
        self.assertEqual(entries[0]['ek_urller_yerel'], ['http://10.0.0.9/x'])

    def test_a_malformed_url_string_fails_only_its_own_card(self):
        """urlparse rejects these; the card fails alone, the queue and new captures go on."""
        for bad in ('http://[oops', 'http://[example.com]/'):
            with self.subTest(url=bad):
                vault = Path(tempfile.mkdtemp(prefix='bozuk-', dir=self.vault.parent))
                broken = yakala.capture(vault, url='https://example.com/a', extra_urls=['http://10.0.0.9/x'])
                note = yakala.capture(vault, text='Bağımsız not')
                path = vault / broken['path']
                meta, body = yakala.read_card(path)
                meta['url'] = bad
                yakala.write_card(path, meta, body)
                with patch.object(yakala, 'tools', return_value=NO_TOOLS):
                    entries = yakala.process(vault, [broken['id'], note['id']])['kartlar']
                self.assertEqual([entry['durum'] for entry in entries], ['hata', 'cikarildi'])
                self.assertIn('Yakala URL hatali', entries[0]['not'])
                self.assertEqual(entries[0]['ek_urller_yerel'], ['http://10.0.0.9/x'])
                other = yakala.capture(vault, url='https://example.org/b')  # the broken card never matches
                self.assertEqual(other['status'], 'yakalandi')

    def test_primary_url_stays_public_only(self):
        for url in ('http://127.0.0.1/doc', 'http://intranet/rapor'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                yakala.capture(self.vault, url=url, extra_urls=['https://example.org/a'])
        self.assertEqual(yakala.cards(self.vault), [])


class BlockListCardTest(unittest.TestCase):
    """Obsidian saves a card's list properties as `- item` lines; no reader or rewrite may drop them."""

    ITEMS = {
        'indented': '  - {}\n',
        'unindented': '- {}\n',
        'double quoted': '  - "{}"\n',
        'single quoted': "- '{}'\n",
        'commented': '  - {} # kendi notum\n',
        'folded': '  - >-\n    {}\n',
    }

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-blok-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def blocks(self, path, item='  - {}\n'):
        """Rewrite every one-line JSON list of the card as a YAML block list."""
        def block(match):
            return match[1] + ':\n' + ''.join(item.format(value) for value in json.loads(match[2]))
        text, count = re.subn(r'(?m)^([a-z_]+): (\[.*\])\n', block, path.read_text(encoding='utf-8'))
        self.assertGreater(count, 0)
        path.write_text(text, encoding='utf-8', newline='\n')
        return text

    def test_a_recapture_keeps_links_files_and_capture_ids(self):
        public, local = ['https://example.org/kaynak', 'https://example.org/b#bolum'], ['http://192.168.1.5/ic']
        for index, (name, item) in enumerate(self.ITEMS.items()):
            with self.subTest(style=name):
                vault = self.root / ('vault-%d' % index)
                vault.mkdir()
                files = [self.root / 'a.txt', self.root / 'b.txt']
                for source in files:
                    source.write_text(source.name, encoding='utf-8')
                first = yakala.capture(vault, url='https://example.com/sayfa', why='ilk', files=files[:1],
                                       extra_urls=public + local, capture_id='a' * 32)
                path = vault / first['path']
                stored = yakala.read_card(path)[0]
                self.blocks(path, item)
                yakala.capture(vault, url='https://example.com/sayfa', why='ikinci')
                meta, body = yakala.read_card(path)
                self.assertEqual((meta.get('ek_urller'), meta.get('ek_urller_yerel'), meta['visibility']),
                                 (public, local, 'private'))
                for part in ['## Ek bağlantılar', '## ' + yakala.LOCAL_LINKS, 'ikinci'] + public + local:
                    self.assertIn(part, body)
                yakala.capture(vault, url='https://example.com/sayfa', files=files[1:], capture_id='b' * 32,
                               extra_urls=['https://example.org/yeni', 'http://10.0.0.7/yeni'])
                meta, body = yakala.read_card(path)
                self.assertEqual(meta['ek_urller'], public + ['https://example.org/yeni'])
                self.assertEqual(meta['ek_urller_yerel'], local + ['http://10.0.0.7/yeni'])
                self.assertEqual(meta['ekli_dosyalar'][:1], stored['ekli_dosyalar'])
                self.assertEqual(len(meta['ekli_dosyalar']), 2)
                self.assertEqual(meta['yakalama_idleri'], ['a' * 32, 'b' * 32])
                self.assertEqual(body.count('## Ek bağlantılar'), 1)
                again = yakala.capture(vault, url='https://example.com/sayfa', capture_id='a' * 32)
                self.assertEqual(again['status'], 'ayni_yakalama')

    def test_a_recapture_keeps_what_the_person_wrote_among_the_links(self):
        first = yakala.capture(self.root, url='https://example.com/sayfa',
                               extra_urls=['https://example.org/a', 'https://example.org/b', 'http://10.0.0.1/x'])
        path = self.root / first['path']
        text = path.read_text(encoding='utf-8')
        text = text.replace('\n- https://example.org/a\n', '\n- https://example.org/a (önce bunu oku)\n')
        text = text.replace('\n- https://example.org/b\n', '\n- https://example.org/b\n\nİkisini cuma günü karşılaştır.\n')
        text = text.rstrip('\n') + '\n\nParolası Ayşe’de.\n'
        path.write_text(text, encoding='utf-8', newline='\n')
        yakala.capture(self.root, url='https://example.com/sayfa', extra_urls=['https://example.org/c', 'http://10.0.0.2/y'])
        body = yakala.read_card(path)[1]
        self.assertIn('## Ek bağlantılar\n\n- https://example.org/a (önce bunu oku)\n- https://example.org/b\n'
                      '- https://example.org/c\n\nİkisini cuma günü karşılaştır.\n\n', body)
        self.assertIn('## ' + yakala.LOCAL_LINKS + '\n\n' + yakala.LOCAL_LINKS_NOTE +
                      '\n\n- http://10.0.0.1/x\n- http://10.0.0.2/y\n\nParolası Ayşe’de.\n', body)
        # The last local link taken out of the list by hand: its line goes, the sentence below it stays.
        meta, body = yakala.read_card(path)
        body = yakala._update_links(body, yakala.LOCAL_LINKS, [], meta['ek_urller_yerel'])
        self.assertIn('## ' + yakala.LOCAL_LINKS + '\n\nParolası Ayşe’de.\n', body)
        self.assertNotIn('http://10.', body)

    def test_a_new_link_goes_below_the_note_of_the_last_one(self):
        a, b, c = ('https://example.org/' + name for name in 'abc')
        for note in ('  - Ayşe önerdi, fiyat listesi burada', 'Ayşe önerdi', '  > Ayşe: buna bak',
                     '\n  Ayşe önerdi.\n\n  Cuma sor.', '  - bak: https://example.org/fiyat\n  - Cuma sor',
                     '  ```\n\n### örnek\n  ```'):
            for rest in ('', '\n\nİkisini karşılaştır.', '\n\n### Sonra\n\n- https://example.org/z', '\n### Sonra\n- [z](https://z.example)'):
                with self.subTest(note=note, rest=rest):
                    head = '# Kart\n\n## Ek bağlantılar\n\n- ' + a + '\n- ' + b + '\n' + note
                    out = yakala._update_links(head + rest + '\n\n## Neden\n', 'Ek bağlantılar', [a, b, c], [a, b])
                    self.assertEqual(out, head + '\n- ' + c + rest + '\n\n## Neden\n')

    def test_a_link_the_person_reformatted_is_not_added_again(self):
        link, longer = 'https://example.org/b', 'https://example.org/b/fiyat'
        for line in ('- [Fiyat listesi]({})', '- [x] {}', '- <{}>', '* {}', '- {}: fiyat', '1. {} (oku)', '- Fiyat: {}.',
                     '- **{}**', '- [{0}]({0})', '- [ad](<{}>)'):
            with self.subTest(line=line):
                body = '## Ek bağlantılar\n\n' + line.format(link) + '\n\n'
                self.assertEqual(yakala._update_links(body, 'Ek bağlantılar', [link], []), body)
                other = '## Ek bağlantılar\n\n' + line.format(longer) + '\n'
                self.assertEqual(yakala._update_links(other, 'Ek bağlantılar', [link], []), other + '- ' + link + '\n\n')

    def test_a_removed_link_keeps_the_note_below_it_in_place(self):
        body = '## Ek bağlantılar\n\n- https://example.org/a\n- https://example.org/b\n  - Ayşe önerdi\n- https://example.org/c\n\n'
        old = ['https://example.org/' + name for name in 'abc']
        self.assertEqual(yakala._update_links(body, 'Ek bağlantılar', old[:1], old), body.replace('- https://example.org/c\n', ''))

    def test_a_local_address_in_a_public_block_list_makes_the_card_private(self):
        first = yakala.capture(self.root, url='https://example.com/sayfa', extra_urls=['https://example.org/a'])
        path = self.root / first['path']
        path.write_text(self.blocks(path).replace('  - https://example.org/a\n',
                                                  '  - https://example.org/a\n  - http://127.0.0.1/elle\n'),
                        encoding='utf-8', newline='\n')
        self.assertEqual(yakala.read_card(path)[0]['visibility'], 'internal')
        yakala.capture(self.root, url='https://example.com/sayfa', why='ikinci')
        meta, body = yakala.read_card(path)
        self.assertEqual((meta.get('ek_urller'), meta.get('ek_urller_yerel'), meta['visibility']),
                         (['https://example.org/a'], ['http://127.0.0.1/elle'], 'private'))
        self.assertIn(yakala.LOCAL_LINKS_NOTE, body)

    def test_isle_hands_on_the_links_and_keeps_the_block_lists(self):
        first = yakala.capture(self.root, url='https://example.com/sayfa',
                               extra_urls=['https://example.org/a', 'http://10.0.0.1/x'])
        path = self.root / first['path']
        self.blocks(path)
        with patch.object(yakala, 'tools', return_value=NO_TOOLS), \
                patch.object(yakala, 'extract', return_value=(None, None, 'yok')):
            entry = yakala.process(self.root, [first['id']])['kartlar'][0]
        self.assertEqual((entry.get('ek_urller'), entry.get('ek_urller_yerel')),
                         (['https://example.org/a'], ['http://10.0.0.1/x']))
        yakala.finish(self.root, first['id'])
        text = path.read_text(encoding='utf-8')
        self.assertIn('ek_urller:\n  - https://example.org/a\nek_urller_yerel:\n  - http://10.0.0.1/x\n', text)

    def test_a_field_without_list_lines_reads_as_before(self):
        path = self.root / 'kart.md'
        for front, expected in (
                ('ek_urller:\nurl: x', {'ek_urller': '', 'url': 'x'}),
                ('ek_urller:', {'ek_urller': ''}),
                ('ek_urller:\n  -\n  - ', {'ek_urller': ''}),
                ('ek_urller: ""\n  - a', {'ek_urller': ''}),
                ('ek_urller: tek\n  - a', {'ek_urller': 'tek'}),
                ('ek:\n  alt:\n    - a', {'ek': ''}),
                ('ek_urller:\nözel:\n  - a', {'ek_urller': ''}),
                ('ek_urller: ["a"]\ntags:\n  - "b"', {'ek_urller': ['a'], 'tags': ['b']})):
            with self.subTest(front=front):
                path.write_text('---\n' + front + '\n---\n\n- govde\n', encoding='utf-8')
                self.assertEqual(yakala.read_card(path), (expected, '- govde\n'))


if __name__ == '__main__':
    unittest.main()
