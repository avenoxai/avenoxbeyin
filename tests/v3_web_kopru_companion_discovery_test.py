"""Regression tests for companion directory discovery in extras/web-kopru/web_kopru.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'extras' / 'web-kopru' / 'web_kopru.py'


def _run_kopru(args, timeout=15):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=timeout,
    )


class WebKopruCompanionDiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.vault = self.base / 'vault'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _write_core(self, folder: Path, text: str = 'Test kimlik metni.'):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'Core.md').write_text(f'---\nvisibility: public\n---\n\n{text}\n', encoding='utf-8')

    def test_finds_companion_folder_ending_in_companion(self):
        self._write_core(self.vault / 'My-Companion', 'Ozel companion icerigi.')
        out = self.base / 'ozet.md'
        res = _run_kopru(['ozet', '--vault', str(self.vault), '--state', str(self.state), '--out', str(out), '--json'])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        data = json.loads(res.stdout)
        self.assertIn('My-Companion/Core.md', data['included'])
        self.assertIn('Ozel companion icerigi.', out.read_text(encoding='utf-8'))

        chk = _run_kopru(['kontrol', '--vault', str(self.vault), '--json'])
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
        self.assertTrue(json.loads(chk.stdout)['companion_found'])

    def test_finds_echo_companion_folder(self):
        self._write_core(self.vault / 'Echo', 'Echo kimlik icerigi.')
        out = self.base / 'ozet.md'
        res = _run_kopru(['ozet', '--vault', str(self.vault), '--state', str(self.state), '--out', str(out), '--json'])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('Echo kimlik icerigi.', out.read_text(encoding='utf-8'))

    def test_finds_custom_folder_holding_core_md(self):
        self._write_core(self.vault / 'Yoldas', 'Yoldas ozel kimlik.')
        out = self.base / 'ozet.md'
        res = _run_kopru(['ozet', '--vault', str(self.vault), '--state', str(self.state), '--out', str(out), '--json'])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('Yoldas ozel kimlik.', out.read_text(encoding='utf-8'))

    def test_skips_archive_companion_folder(self):
        self._write_core(self.vault / '850-Companion-Archive', 'ESKI ARSIV KIMLIGI')
        out = self.base / 'ozet.md'
        res = _run_kopru(['ozet', '--vault', str(self.vault), '--state', str(self.state), '--out', str(out), '--json'])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        text = out.read_text(encoding='utf-8')
        self.assertNotIn('ESKI ARSIV KIMLIGI', text)
        self.assertEqual(json.loads(res.stdout)['included'], [])

    def test_archive_alongside_active_companion_is_not_ambiguous(self):
        self._write_core(self.vault / '850-Companion-Archive', 'ESKI ARSIV KIMLIGI')
        self._write_core(self.vault / 'My-Companion', 'AKTIF KIMLIK')
        out = self.base / 'ozet.md'
        res = _run_kopru(['ozet', '--vault', str(self.vault), '--state', str(self.state), '--out', str(out), '--json'])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        text = out.read_text(encoding='utf-8')
        self.assertIn('AKTIF KIMLIK', text)
        self.assertNotIn('ESKI ARSIV KIMLIGI', text)

    def test_multiple_active_companions_fail_as_ambiguous(self):
        self._write_core(self.vault / 'Alpha-Companion', 'BIRINCI')
        self._write_core(self.vault / 'Beta-Companion', 'IKINCI')
        out = self.base / 'ozet.md'
        res = _run_kopru(['ozet', '--vault', str(self.vault), '--state', str(self.state), '--out', str(out), '--json'])
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout)['error'], 'ambiguous_companion')

    def test_respects_disabled_companion_part_switch(self):
        self._write_core(self.vault / 'My-Companion', 'KAPALI KIMLIK')
        (self.vault / '.beyin-parts.json').write_text(
            json.dumps({'version': 1, 'off': ['seed/companion']}), encoding='utf-8'
        )
        out = self.base / 'ozet.md'
        res = _run_kopru(['ozet', '--vault', str(self.vault), '--state', str(self.state), '--out', str(out), '--json'])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn('KAPALI KIMLIK', out.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
