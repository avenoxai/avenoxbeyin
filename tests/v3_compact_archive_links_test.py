"""Moved companion text keeps working relative links in the Arşiv/ subfolder; synthetic vault only."""
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from urllib.parse import unquote

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_compact as compact
NOW = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
LINK = re.compile(r'\]\((<[^>]+>|[^\s)]+)\)')


def handoff(newline):
    lines = ['# Handoff', '', '## 2026-10-01 09:00', 'OLD_PAYLOAD_UNIQUE',
             'Kaynak: [plan](../Projeler/Sentetik/Plan.md), [boşluklu](<../Projeler/Sentetik/Boş Not.md>), '
             '[yüzde](../Projeler/Sentetik%20Klasor/Not.md)',
             '[ref]: ../Projeler/Sentetik/Plan.md',
             'Dokunulmaz: [web](https://example.com/a.md) [[Wiki Not]] [bölüm](#baslik) `[kod](../kod.md)`',
             '```', '[çit](../cit.md)', '```',
             'Sentetik eski açıklama. ' * 180, '',
             '## 2026-10-26 09:00', 'NEW_PAYLOAD_UNIQUE']
    return newline.join(lines) + newline


class ArchiveLinkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='compact-links-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.state.mkdir()
        self.target = self.vault / '850-Companion'
        self.target.mkdir(parents=True)
        for rel in ('Projeler/Sentetik/Plan.md', 'Projeler/Sentetik/Boş Not.md', 'Projeler/Sentetik Klasor/Not.md'):
            (self.vault / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.vault / rel).write_text('x', encoding='utf-8')

    def run_case(self, newline):
        live = self.target / 'Last-Session.md'
        live.write_bytes(handoff(newline).encode('utf-8'))
        for target in LINK.findall(live.read_text(encoding='utf-8')):
            if target.lstrip('<').startswith('../Projeler'):
                self.assertTrue((self.target / unquote(target.strip('<>'))).is_file(), target)
        self.assertEqual(compact.compact(self.vault, self.state, now=NOW)['status'], 'compacted')
        archive = self.target / 'Arşiv' / 'Last-Session-2026-10.md'
        raw = archive.read_bytes().decode('utf-8')
        self.assertIn('OLD_PAYLOAD_UNIQUE', raw)
        moved = [t for t in LINK.findall(raw) if 'Projeler' in t]
        self.assertEqual(len(moved), 3, moved)
        for target in moved:
            self.assertTrue((archive.parent / unquote(target.strip('<>'))).is_file(), target)
        self.assertIn('[ref]: ../../Projeler/Sentetik/Plan.md', raw)
        for kept in ('](https://example.com/a.md)', '[[Wiki Not]]', '](#baslik)', '`[kod](../kod.md)`',
                     newline + '[çit](../cit.md)' + newline):
            self.assertIn(kept, raw)
        if newline == '\r\n':
            self.assertNotIn('\n', raw.replace('\r\n', ''))
        # The move record still verifies: its sha256 covers the rewritten payload.
        moves, _ = compact._archive_history(self.target, 'Last-Session.md', self.vault)
        self.assertTrue(any('OLD_PAYLOAD_UNIQUE' in payload for payload, _ in moves.values()),
                        'move record did not verify')

    def test_lf(self):
        self.run_case('\n')

    def test_crlf(self):
        self.run_case('\r\n')


if __name__ == '__main__':
    unittest.main()
