"""Inbox card reads take only bounded regular files; a card rewrite keeps the user's other properties.

A cloned, shared or synced vault can carry an inbox entry Yakala did not write: a link to a device,
a pipe, a huge file or a deeply nested frontmatter value. Card readers must skip such an entry
without blocking, streaming without end or raising, so SessionStart and the other cards keep working.
A status update (bitti, isle, the agent) must not drop list or flow properties such as a private tag.
"""
from pathlib import Path
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env, isolate_user_state

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as engine  # noqa: E402
import beyin_v3_sync as sync  # noqa: E402
import beyin_v3_yakala as yakala  # noqa: E402
import beyin_v3_yakala_notice as notice  # noqa: E402
isolate_user_state(yakala)

CARD = ('---\ntur: yakala\ndurum: bekliyor\nkaynak_turu: makale\nbaslik: Ekstre\n'
        'url: https://example.com/{name}\nvisibility: internal\n{extra}---\n\n# Ekstre\n\n## Neden\n\nOzetle\n')


def card(name, extra='', status='bekliyor'):
    return CARD.format(name=name, extra=extra).replace('durum: bekliyor', 'durum: ' + status)


class YakalaCardReadWriteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='yakala-card-rw-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.inbox = self.vault / yakala.DEFAULT_INBOX
        self.inbox.mkdir(parents=True)
        (self.inbox / 'gercek.md').write_text(card('gercek'), encoding='utf-8')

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
        self.assertEqual(result['notice'], result['source'])
        self.assertEqual(result['pending'], 1)
        self.assertEqual(result['cards'], ['gercek'])

    def test_linked_card_is_not_read(self):
        outside = self.root / 'disarida.md'
        outside.write_text(card('disarida'), encoding='utf-8')
        try:
            (self.inbox / 'bagli.md').symlink_to(outside)
        except (OSError, NotImplementedError) as exc:  # Windows without the symlink privilege
            self.skipTest('symlinks unavailable: ' + str(exc))
        self.assertEqual([item['id'] for item in yakala.cards(self.vault, self.state)], ['gercek'])
        self.assertEqual(yakala.pending(self.vault, self.state), 1)
        self.assertIn('Yakalanan 1 kaynak bekliyor', notice.session_notice(self.vault, self.state))

    def test_linked_or_oversized_card_is_not_read(self):
        outside = self.root / 'disarida.md'
        outside.write_text(card('disarida'), encoding='utf-8')
        try:
            (self.inbox / 'bagli.md').symlink_to(outside)
        except (OSError, NotImplementedError) as exc:  # Windows without the symlink privilege
            self.skipTest('symlinks unavailable: ' + str(exc))
        (self.inbox / 'buyuk.md').write_text(card('buyuk') + 'x' * 4096, encoding='utf-8')
        with patch.object(yakala, 'CARD_BYTES', 2048), patch.object(notice, 'CARD_BYTES', 2048):
            self.assertEqual([item['id'] for item in yakala.cards(self.vault, self.state)], ['gercek'])
            self.assertEqual(yakala.pending(self.vault, self.state), 1)
            self.assertIn('Yakalanan 1 kaynak bekliyor', notice.session_notice(self.vault, self.state))
        with self.assertRaises(ValueError):
            yakala.find_card(self.vault, 'bagli', self.state)

    def test_deeply_nested_frontmatter_value_does_not_break_other_cards(self):
        deep = 'x: ' + '[' * 100000 + ']' * 100000 + '\n'
        (self.inbox / 'derin.md').write_text(card('derin', deep), encoding='utf-8')
        (self.inbox / 'yabanci.md').write_text('---\n' + deep + '---\n\nsenkron notu\n', encoding='utf-8')
        listed = yakala.listing(self.vault, state=self.state)
        self.assertEqual(sorted(row['id'] for row in listed['kartlar']), ['derin', 'gercek'])
        self.assertEqual(yakala.find_card(self.vault, 'gercek', self.state)['meta']['durum'], 'bekliyor')
        with contextlib.redirect_stdout(io.StringIO()):
            yakala.main(['bitti', 'derin', '--json'], vault=self.vault, state=self.state)
        text = (self.inbox / 'derin.md').read_text(encoding='utf-8')
        self.assertIn(deep, text, 'the unparsed value is kept as it was')
        self.assertEqual(yakala.find_card(self.vault, 'derin', self.state)['meta']['durum'], 'islendi')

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
        cases = {
            '"a [b"': 'a [b',
            '["x]", 1]': ['x]', 1],
            '["a\\"[[", {"b": "]}"}]': ['a"[[', {'b': ']}'}],
            '["' + '[' * 100 + '"]': ['[' * 100],
            '[' * 64 + ']' * 64: json.loads('[' * 64 + ']' * 64),
            '[' * 65 + ']' * 65: '[' * 65 + ']' * 65,
            '[{"a":' * 33 + '1' + '}]' * 33: '[{"a":' * 33 + '1' + '}]' * 33,
            '["\\\\", [[1]]]': ['\\', [[1]]],
            '"yarim': 'yarim',
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw[:40]):
                self.assertEqual(yakala._value(raw), expected)
                self.assertEqual(notice._value(raw), expected)

    def two_text_cards(self):
        (self.inbox / 'gercek.md').unlink()
        first = yakala.capture(self.vault, text='birinci kart', why='deneme', state=self.state)
        second = yakala.capture(self.vault, text='ikinci kart', why='deneme', state=self.state)
        return sorted([self.vault / first['path'], self.vault / second['path']])

    def run_queue(self, during_first_extract=None):
        real, calls = yakala.extract, []

        def extract(vault, card, *args, **kwargs):
            calls.append(card['id'])
            if during_first_extract and len(calls) == 1:
                during_first_extract()  # a sync lands while the queue is busy with this card
            return real(vault, card, *args, **kwargs)
        with patch.object(yakala, 'extract', extract), patch.object(yakala, 'tools', lambda: {}):
            return yakala.process(self.vault, state=self.state)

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

    def test_queue_does_not_read_a_card_that_became_a_link(self):
        first, second = self.two_text_cards()
        outside = self.root / 'disarida.txt'
        outside.write_text('DISARIDAKI-ISARET\n', encoding='utf-8')

        def swap():
            second.unlink()
            second.symlink_to(outside)
        try:
            os.symlink(outside, self.root / 'deneme-baglanti')
        except (OSError, NotImplementedError) as exc:  # Windows without the symlink privilege
            self.skipTest('symlinks unavailable: ' + str(exc))
        result = self.run_queue(swap)
        rows = {row['id']: row for row in result['kartlar']}
        self.assertEqual(rows[first.stem]['durum'], 'cikarildi')
        self.assertEqual(rows[second.stem]['durum'], 'hata')
        self.assertTrue(second.is_symlink(), 'the linked entry is left alone')
        self.assertEqual(outside.read_text(encoding='utf-8'), 'DISARIDAKI-ISARET\n')
        written = [path.read_text(encoding='utf-8') for path in self.inbox.rglob('*')
                   if path.is_file() and not path.is_symlink()]
        self.assertFalse([text for text in written if 'DISARIDAKI-ISARET' in text])

    def test_queue_does_not_commit_over_a_card_that_became_a_link_during_its_extract(self):
        first, _ = self.two_text_cards()
        outside = self.root / 'disarida.md'
        outside.write_text(first.read_text(encoding='utf-8'), encoding='utf-8')

        def swap():
            first.unlink()
            first.symlink_to(outside)  # the same bytes, behind a link
        try:
            os.symlink(outside, self.root / 'deneme-baglanti')
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        before = outside.read_text(encoding='utf-8')
        result = self.run_queue(swap)
        row = {row['id']: row for row in result['kartlar']}[first.stem]
        self.assertEqual(row['durum'], 'hata')
        self.assertTrue(first.is_symlink())
        self.assertEqual(outside.read_text(encoding='utf-8'), before)
        self.assertFalse((self.inbox / yakala.RAW / (first.stem + '.md')).exists())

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
            with contextlib.redirect_stdout(io.StringIO()):
                yakala.main(['bitti', name, '--json'], vault=self.vault, state=self.state)
            text = (self.inbox / (name + '.md')).read_text(encoding='utf-8')
            self.assertIn(extra, text, name)
            self.assertEqual(visibility(name), 'private', name)
            meta = yakala.find_card(self.vault, name, self.state)['meta']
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

    def test_kept_last_line_ending_in_another_line_separator_keeps_the_card_readable(self):
        # str.splitlines() also ends a line at these; the closing --- must still start its own line.
        separators = [' ', ' ', '\x85', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e']
        body = '# Kart\n\nSayfadan alinan metin:\ndurum: bekliyor\n\n---\n\nalt bilgi\n'
        for index, separator in enumerate(separators):
            name = 'ayirici-%d' % index
            (self.inbox / (name + '.md')).write_text(
                '---\ntur: yakala\ndurum: bekliyor\nkaynak_turu: makale\nbaslik: Kart\n'
                'islendi: "2026-01-01T00:00:00+03:00"\nnot: synced' + separator + '\n---\n\n' + body,
                encoding='utf-8')
        for index, separator in enumerate(separators):
            name = 'ayirici-%d' % index
            with contextlib.redirect_stdout(io.StringIO()):
                yakala.main(['bitti', name, '--json'], vault=self.vault, state=self.state)
            found = yakala.find_card(self.vault, name, self.state)
            self.assertIsNotNone(found, repr(separator))
            self.assertEqual((found['meta']['durum'], found['meta']['not'], found['meta']['baslik']),
                             ('islendi', 'synced', 'Kart'), repr(separator))
            self.assertTrue(found['body'].startswith(body), repr(separator))  # bitti appends its own section
            meta, _ = sync.parse((self.inbox / (name + '.md')).read_text(encoding='utf-8'))
            self.assertEqual(meta.get('durum'), 'islendi', repr(separator))
        listed = {item['id']: item['meta']['durum'] for item in yakala.cards(self.vault, self.state)}
        self.assertEqual({name: listed.get(name) for name in listed if name.startswith('ayirici-')},
                         {'ayirici-%d' % index: 'islendi' for index in range(len(separators))})

    def test_removed_last_field_after_a_line_separator_keeps_the_closing_delimiter(self):
        path = self.inbox / 'son-alan.md'
        path.write_text('---\ntur: yakala\ndurum: hata\nbaslik: Kart\nnot: synced hata: "eski"\n---\n\n'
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
        # PowerShell 5.1 `Set-Content -Encoding utf8` and some editors put a BOM first; sync reads past it.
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

    def test_failed_card_write_leaves_no_staging_copy(self):
        with patch.object(yakala.os, 'replace', side_effect=OSError('disk dolu')):
            with self.assertRaises(OSError):
                yakala.finish(self.vault, 'gercek', state=self.state)
        self.assertEqual(sorted(item.name for item in self.inbox.iterdir()), ['gercek.md'])
        self.assertIn('durum: bekliyor', (self.inbox / 'gercek.md').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
