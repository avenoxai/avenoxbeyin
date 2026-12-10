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

    def run_reader(self, code):
        """Run a reader in a child, so a read that blocks fails the test instead of hanging it."""
        env = inherited_env(PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE='1', HOME=str(self.root / 'home'),
                            BEYIN_V3_NO_SPAWN='1')
        try:
            done = subprocess.run([sys.executable, '-c', code, str(self.vault), str(self.state)],
                                  capture_output=True, text=True, encoding='utf-8', env=env, timeout=60,
                                  stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            self.fail('card reader blocked on a non-regular inbox entry')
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

    def test_failed_card_write_leaves_no_staging_copy(self):
        with patch.object(yakala.os, 'replace', side_effect=OSError('disk dolu')):
            with self.assertRaises(OSError):
                yakala.finish(self.vault, 'gercek', state=self.state)
        self.assertEqual(sorted(item.name for item in self.inbox.iterdir()), ['gercek.md'])
        self.assertIn('durum: bekliyor', (self.inbox / 'gercek.md').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
