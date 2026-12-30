import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env
from v3_yakala_helpers import SCRIPTS, YakalaCase, yakala
import beyin_v3 as engine
import beyin_v3_sync as sync
import beyin_v3_yakala_notice as notice

CARD = ('---\ntur: yakala\ndurum: bekliyor\nkaynak_turu: makale\nbaslik: Ekstre\n'
        'url: https://example.com/{name}\nvisibility: internal\n{extra}---\n\n# Ekstre\n\n## Neden\n\nOzetle\n')

def card(name, extra='', status='bekliyor'):
    return CARD.format(name=name, extra=extra).replace('durum: bekliyor', 'durum: ' + status)

class YakalaCardReadWriteTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.inbox = self.vault / yakala.DEFAULT_INBOX
        self.inbox.mkdir(parents=True)
        (self.inbox / 'gercek.md').write_text(card('gercek'), encoding='utf-8')

    def finish(self, name):
        with contextlib.redirect_stdout(io.StringIO()):
            yakala.main(['bitti', name, '--json'], vault=self.vault, state=self.state)
        return yakala.find_card(self.vault, name, self.state)

    def run_reader(self, code, blocked='card reader blocked on a non-regular inbox entry'):
        """Run a reader in a child, so a read that blocks fails the test instead of hanging it."""
        env = inherited_env(PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE='1', HOME=str(self.root / 'home'),
                            BEYIN_V3_NO_SPAWN='1')
        try:
            done = subprocess.run([sys.executable, '-c', code, str(self.vault), str(self.state)],
                                  capture_output=True, text=True, encoding='utf-8', env=env, timeout=60,
                                  stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            self.fail(blocked)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes are POSIX only')
    def test_pipe_or_link_to_pipe_in_inbox_does_not_block_readers(self):
        os.mkfifo(self.inbox / 'paylasilan.md')
        os.mkfifo(self.root / 'boru')
        (self.inbox / 'baglanti.md').symlink_to(self.root / 'boru')
        result = self.run_reader(
            'import json, sys, beyin_v3_yakala as y, beyin_v3_yakala_notice as n\n'
            'print(json.dumps({"notice": n.session_notice(sys.argv[1], sys.argv[2]),\n'
            '                  "source": y.session_notice(sys.argv[1], sys.argv[2]),\n'
            '                  "pending": y.pending(sys.argv[1], sys.argv[2]),\n'
            '                  "cards": [c["id"] for c in y.cards(sys.argv[1], sys.argv[2])]}))\n')
        self.assertIn('Yakalanan 1 kaynak bekliyor', result['notice'])
        self.assertEqual((result['notice'], result['pending'], result['cards']), (result['source'], 1, ['gercek']))

    def test_linked_or_oversized_card_is_not_read(self):
        self.link(self.inbox / 'bagli.md', self.file('disarida.md', card('disarida')))
        (self.inbox / 'buyuk.md').write_text(card('buyuk') + 'x' * 4096, encoding='utf-8')
        with patch.object(yakala, 'CARD_BYTES', 2048), patch.object(notice, 'CARD_BYTES', 2048):
            self.assertEqual([item['id'] for item in yakala.cards(self.vault, self.state)], ['gercek'])
            self.assertEqual(yakala.pending(self.vault, self.state), 1)
            self.assertIn('Yakalanan 1 kaynak bekliyor', notice.session_notice(self.vault, self.state))
        self.assertRaises(ValueError, yakala.find_card, self.vault, 'bagli', self.state)

    def test_linked_or_junctioned_inbox_directory_is_not_read(self):
        from pathlib import Path
        from types import SimpleNamespace
        outside = self.root / 'outside-inbox'
        outside.mkdir()
        (outside / 'secret-card.md').write_text(card('secret-card'), encoding='utf-8')
        real_lstat = os.lstat

        def fake_lstat(path, *args, **kwargs):
            info = real_lstat(path, *args, **kwargs)
            if Path(path) == self.inbox:
                return SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=0xA0000003)
            return info

        with patch.object(os, 'lstat', fake_lstat):
            self.assertEqual(notice.session_notice(self.vault, self.state), '')
            self.assertEqual(yakala.session_notice(self.vault, self.state), '')
            self.assertEqual(yakala.pending(self.vault, self.state), 0)
            self.assertEqual(yakala.cards(self.vault, self.state), [])

        (self.inbox / 'gercek.md').unlink()
        self.inbox.rmdir()
        try:
            self.inbox.symlink_to(outside, target_is_directory=True)
        except OSError:
            return
        self.assertEqual(notice.session_notice(self.vault, self.state), '')
        self.assertEqual(yakala.session_notice(self.vault, self.state), '')
        self.assertEqual(yakala.pending(self.vault, self.state), 0)
        self.assertEqual(yakala.cards(self.vault, self.state), [])

    def test_unterminated_escaped_value_is_parsed_in_linear_time(self):
        # A frontmatter value that opens a string and never closes it must cost one pass, like
        # json.loads itself: every full-card reader parses every inbox note before it checks the type.
        endless = '\\"' * 500000  # 1 MB of escaped quotes and no closing quote
        (self.inbox / 'paylasilan-not.md').write_text(
            '---\nbaslik: "' + endless + '\nliste: ["' + endless + '\n---\n\nnot\n', encoding='utf-8')
        result = self.run_reader(
            'import json, sys, beyin_v3_yakala as y, beyin_v3_yakala_notice as n\n'
            'raw = \'["\' + \'\\\\"\' * 500000\n'
            'kept = [len(y._value(raw)), len(n._value(raw))]\n'
            'listed = [c["id"] for c in y.cards(sys.argv[1], sys.argv[2])]\n'
            'added = y.capture(sys.argv[1], url="https://example.com/yazi", why="deneme", state=sys.argv[2])\n'
            'print(json.dumps({"kept": kept, "cards": listed, "added": added["path"]}))\n',
            blocked='an unterminated frontmatter value stalled the card readers')
        self.assertEqual(result['kept'], [1000001, 1000001], 'the broken value stays text')
        self.assertEqual(result['cards'], ['gercek'])
        self.assertTrue(result['added'].endswith('.md'))

    def test_nesting_cap_reads_strings_and_brackets_like_json(self):
        for raw in ('"a [b"', '["x]", 1]', '["a\\"[[", {"b": "]}"}]', '["' + '[' * 100 + '"]',
                    '[' * 64 + ']' * 64, '["\\\\", [[1]]]'):
            self.assertEqual([parse(raw) for parse in (yakala._value, notice._value)], [json.loads(raw)] * 2)
        for raw in ('[' * 65 + ']' * 65, '[{"a":' * 33 + '1' + '}]' * 33):
            self.assertEqual((yakala._value(raw), notice._value(raw)), (raw, raw))

    def two_text_cards(self):
        (self.inbox / 'gercek.md').unlink()
        first = yakala.capture(self.vault, text='birinci kart', why='deneme', state=self.state)
        second = yakala.capture(self.vault, text='ikinci kart', why='deneme', state=self.state)
        return sorted([self.vault / first['path'], self.vault / second['path']])

    def run_queue(self, during_first_extract=None, retry=False):
        real, calls = yakala.extract, []
        def extract(vault, card, *args, **kwargs):
            calls.append(card['id'])
            if during_first_extract and len(calls) == 1:
                during_first_extract()  # a sync lands while the queue is busy with this card
            return real(vault, card, *args, **kwargs)
        with patch.object(yakala, 'extract', extract), patch.object(yakala, 'tools', lambda: {}):
            return yakala.process(self.vault, state=self.state, retry=retry)

    def test_queue_does_not_reopen_a_card_finished_while_waiting(self):
        first, second = self.two_text_cards()
        result = self.run_queue(lambda: self.finish(second.stem))
        self.assertEqual(yakala.read_card(second)[0]['durum'], 'islendi')
        self.assertFalse((self.inbox / yakala.RAW / second.name).exists())
        self.assertEqual([row['id'] for row in result['kartlar']], [first.stem])
        self.assertEqual(result['islenen'], 1)

    def test_retry_skips_a_resolved_error_but_an_explicit_id_can_still_run(self):
        first, second = self.two_text_cards()
        self.edit(second, durum='hata', hata='Dosya şu anda okunamıyor')
        result = self.run_queue(lambda: self.finish(second.stem), retry=True)
        self.assertEqual([row['id'] for row in result['kartlar']], [first.stem])
        self.assertEqual(yakala.read_card(second)[0]['durum'], 'islendi')
        with patch.object(yakala, 'tools', return_value={}):
            explicit = yakala.process(self.vault, [second.stem], state=self.state)
        self.assertEqual(explicit['kartlar'][0]['durum'], 'cikarildi')

    def test_retry_skips_a_web_clipper_card_whose_page_was_fetched_while_waiting(self):
        first, second = self.two_text_cards()
        third = self.vault / yakala.capture(self.vault, text='ucuncu kart', why='deneme', state=self.state)['path']
        missing = yakala._PAGE_MISSING + yakala._PAGE_RETRY
        for path in (second, third):
            self.edit(path, durum='cikarildi', yontem='web-clipper', uyari=missing)

        def fetch_second():
            meta, body = yakala.read_card(second)
            meta.update(durum='cikarildi', yontem='http')
            meta.pop('uyari', None)
            yakala.write_card(second, meta, body)

        result = self.run_queue(fetch_second, retry=True)
        self.assertEqual([row['id'] for row in result['kartlar']], [first.stem, third.stem])
        self.assertEqual(yakala.read_card(second)[0]['yontem'], 'http')
        self.assertIsNone(yakala.read_card(second)[0].get('uyari'))
        with patch.object(yakala, 'tools', return_value={}):
            explicit = yakala.process(self.vault, [second.stem], state=self.state)
        self.assertEqual(explicit['kartlar'][0]['id'], second.stem)

    def test_queue_survives_a_nesting_ladder_at_every_stack_depth(self):
        # Whether a nested value parses must not depend on how deep the caller is: one field in
        # this range used to parse while reading and overflow while the rewrite encoded it.
        poisoned, clean = self.two_text_cards()
        ladder = ''.join('d%d: %s%s\n' % (n, '[' * n, ']' * n) for n in range(700, 1001))
        text = poisoned.read_text(encoding='utf-8')
        poisoned.write_text(text.replace('\n---\n', '\n' + ladder + '---\n', 1), encoding='utf-8')
        result = self.run_queue()
        self.assertEqual([row['durum'] for row in result['kartlar']], ['cikarildi', 'cikarildi'])
        self.assertEqual(yakala.find_card(self.vault, clean.stem, self.state)['meta']['durum'], 'cikarildi')
        self.assertIn(ladder, poisoned.read_text(encoding='utf-8'), 'the deep fields are kept as they were')

    def check_link_swap(self, index):
        paths = self.two_text_cards()
        path = paths[index]
        # Same bytes on commit, foreign text on read.
        data = path.read_bytes() if index == 0 else b'DISARIDAKI-ISARET\n'
        outside = self.file('outside.md', data)
        self.link(self.root / 'probe', outside)
        def swap():
            path.unlink()
            path.symlink_to(outside)

        rows = {r['id']: r['durum'] for r in self.run_queue(swap)['kartlar']}
        self.assertEqual(rows[path.stem], 'hata')
        self.assertTrue(path.is_symlink())
        self.assertEqual(outside.read_bytes(), data)
        self.assertFalse((self.inbox / yakala.RAW / (path.stem + '.md')).exists())
        if index:
            self.assertEqual(rows[paths[0].stem], 'cikarildi')
            for f in self.inbox.rglob('*'):
                if not f.is_symlink() and f.is_file():
                    self.assertNotIn(data.strip(), f.read_bytes())

    def test_symlink_before_read(self):
        self.check_link_swap(1)

    def test_symlink_before_commit(self):
        self.check_link_swap(0)

    def test_status_update_keeps_list_flow_and_comment_properties(self):
        variants = {
            'liste': 'tags:\n  - gizli\n  - okuma\n',
            'akis': 'tags: [gizli, okuma]\n',
            'yorum': 'tags: gizli # kendi notum\n',
            'alt': 'aliases:\n  - Banka\ntags:\n  - private/finans\ncssclasses:\n  - genis\n',
        }
        for name, extra in variants.items():
            (self.inbox / (name + '.md')).write_text(card(name, extra), encoding='utf-8')
        def visibility(name):
            meta, _ = sync.parse((self.inbox / (name + '.md')).read_text(encoding='utf-8'))
            return engine.effective_visibility(meta)
        self.assertEqual({name: visibility(name) for name in variants}, dict.fromkeys(variants, 'private'))
        for name, extra in variants.items():
            meta = self.finish(name)['meta']
            text = (self.inbox / (name + '.md')).read_text(encoding='utf-8')
            self.assertIn(extra, text, name)
            self.assertEqual(visibility(name), 'private', name)
            self.assertEqual((meta['durum'], meta['visibility']), ('islendi', 'internal'), name)
            self.assertTrue(meta.get('islendi'), name)

    def test_rewrite_still_replaces_and_removes_yakala_fields(self):
        path = self.inbox / 'hata.md'
        path.write_text(card('hata', 'hata: "eski"\ntags:\n  - gizli\n', status='hata'), encoding='utf-8')
        found = yakala.find_card(self.vault, 'hata', self.state)
        meta = dict(found['meta'])
        meta.pop('hata')
        meta.update(durum='cikarildi', yontem='web')
        yakala.write_card(path, meta, found['body'])
        text = path.read_text(encoding='utf-8')
        self.assertNotIn('hata:', text)
        self.assertIn('durum: "cikarildi"\n', text)
        self.assertIn('tags:\n  - gizli\n', text)
        self.assertTrue(text.rstrip().endswith('## Neden\n\nOzetle'))
        again = yakala.find_card(self.vault, 'hata', self.state)['meta']
        self.assertEqual((again['durum'], again['yontem'], again['tur']), ('cikarildi', 'web', 'yakala'))

    def test_line_separator_never_swallows_the_frontmatter_delimiter(self):
        body = '# Kart\n\ndurum: bekliyor\n\n---\n\nalt bilgi\n'
        for sep in '\u2028\u2029\x85\x0b\x0c\x1c\x1d\x1e':
            name = f'kart-{ord(sep)}'
            path = self.inbox / (name + '.md')
            path.write_text(f'---\ntur: yakala\ndurum: bekliyor\nnot: synced{sep}\n---\n\n' + body, encoding='utf-8')
            found = self.finish(name)
            self.assertEqual((found['meta']['durum'], found['meta']['not']), ('islendi', 'synced'))
            self.assertTrue(found['body'].startswith(body))
            self.assertEqual(sync.parse(path.read_text(encoding='utf-8'))[0].get('durum'), 'islendi')

    def test_removed_last_field_after_a_line_separator_keeps_the_closing_delimiter(self):
        path = self.inbox / 'son-alan.md'
        path.write_text('---\ntur: yakala\ndurum: hata\nbaslik: Kart\nnot: synced\u2028hata: "eski"\n---\n\n'
                        '# Kart\n\nmetin\n', encoding='utf-8')
        found = yakala.find_card(self.vault, 'son-alan', self.state)
        meta = dict(found['meta'])
        meta.pop('hata')
        yakala.write_card(path, meta, found['body'])
        again = yakala.find_card(self.vault, 'son-alan', self.state)
        self.assertIsNotNone(again)
        self.assertEqual((again['meta'], again['body']),
                         ({'tur': 'yakala', 'durum': 'hata', 'baslik': 'Kart', 'not': 'synced'}, '# Kart\n\nmetin\n'))

    def test_a_card_saved_with_a_utf8_bom_stays_a_card(self):
        path = self.inbox / 'gercek.md'
        path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
        self.assertEqual([item['id'] for item in yakala.cards(self.vault, self.state)], ['gercek'])
        self.assertEqual(yakala.pending(self.vault, self.state), 1)
        for reader in (yakala, notice):
            self.assertIn('Yakalanan 1 kaynak bekliyor', reader.session_notice(self.vault, self.state))
        again = yakala.capture(self.vault, url='https://example.com/gercek', why='ikinci', state=self.state)
        self.assertEqual((again['status'], again['id']), ('mevcut_karta_eklendi', 'gercek'))
        text = path.read_text(encoding='utf-8')
        self.assertTrue(text.startswith('---\ntur: yakala\n'), 'the rewrite keeps the header lines, without the BOM')
        self.assertIn('Ozetle', text)
        self.assertIn('ikinci', text)
        path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
        self.assertEqual(yakala.finish(self.vault, 'gercek', state=self.state)['status'], 'islendi')
        self.assertEqual(yakala.find_card(self.vault, 'gercek', self.state)['meta']['durum'], 'islendi')

    def test_queue_processes_a_bom_card_and_still_compares_its_original_bytes(self):
        for path in self.two_text_cards():
            path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
        first, second = sorted(self.inbox.glob('*.md'))
        plain = first.read_bytes()[3:]
        # Only the BOM goes while the first card is extracted: other bytes, so no commit over it.
        rows = {row['id']: row for row in self.run_queue(lambda: first.write_bytes(plain))['kartlar']}
        self.assertEqual({key: row['durum'] for key, row in rows.items()},
                         {first.stem: 'hata', second.stem: 'cikarildi'})
        self.assertIn('Kart islenirken degisti', rows[first.stem]['not'])
        self.assertEqual(first.read_bytes(), plain)
        self.assertEqual(yakala.find_card(self.vault, second.stem, self.state)['meta']['durum'], 'cikarildi')

    def test_recapture_returns_posix_vault_path_matching_initial_capture(self):
        first = yakala.capture(self.vault, url='https://example.com/yeni', why='ilk', state=self.state)
        again = yakala.capture(self.vault, url='https://example.com/yeni', why='ikinci', state=self.state)
        other = yakala.capture(self.vault, url='https://example.com/baska', why='farkli', state=self.state)
        self.assertEqual(again['status'], 'mevcut_karta_eklendi')
        self.assertEqual(again['path'], first['path'])
        self.assertNotIn('\\', again['path'])
        self.assertEqual(yakala._agent_parts(again['path']), again['path'].split('/'))
        self.assertNotEqual(other['path'], first['path'])
        self.assertNotIn('\\', other['path'])
        # str() of a path only differs on Windows; the shared spelling is checked on every system.
        with patch.object(yakala, '_vault_path', side_effect=lambda vault, path: 'kasa:' + path.name):
            again = yakala.capture(self.vault, url='https://example.com/yeni', why='son', state=self.state)
        self.assertEqual(again['path'], 'kasa:' + first['path'].rsplit('/', 1)[-1])
