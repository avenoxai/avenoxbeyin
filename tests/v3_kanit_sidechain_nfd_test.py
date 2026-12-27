"""The last real user request needs evidence, including in decomposed text and BOM input."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unicodedata
import unittest

from v3_package_helpers import ROOT, isolated_env

SCRIPT = ROOT / 'extras/kanit-denetcisi/kanit.py'
spec = importlib.util.spec_from_file_location('kanit', SCRIPT)
kanit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kanit)


class KanitTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.rules = self.root / 'kurallar.json'
        rule = dict(ad='posta', kanit='posta', mod='engelle', niyet=[r'posta|mail\s+geldi\s+mi'])
        self.rules.write_text(json.dumps({'kurallar': [rule]}), encoding='utf-8')

    def request(self, prompt, sidechain=False):
        rows = [dict(type='user', timestamp='2026-12-25T10:00:00Z', message=dict(content=prompt))]
        if sidechain:
            rows.append(dict(type='user', isSidechain=True, timestamp='2026-12-25T10:00:05Z',
                             message=dict(content='Dosyaları özetle')))
        rows.append(dict(type='assistant', timestamp='2026-12-25T10:01:10Z', message=dict(content='Tamam.')))
        path = self.root / 'session.jsonl'
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        return dict(session_id='s1', transcript_path=str(path), stop_hook_active=False)

    def test_last_user_request(self):
        for prompt, side in (('Mail geldi mi kontrol et', True), (unicodedata.normalize('NFD', 'MAİL GELDİ Mİ'), False)):
            with self.subTest(prompt=prompt):
                result = kanit.stop(self.request(prompt, side), self.rules, self.root)
                self.assertEqual(result['decision'], 'block')

    def test_newest_evidence_wins_over_last_line(self):
        rows = [dict(zaman='2026-12-25T10:' + stamp + '+00:00', ad='posta', parcalar={'Outlook': status})
                for stamp, status in (('01:00', 'hata'), ('00:30', 'tamam'))]
        (self.root / kanit.KANIT_DOSYASI).write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
        result = kanit.stop(self.request('mail geldi mi'), self.rules, self.root)
        self.assertEqual(result['decision'], 'block')
        self.assertIn('Outlook', result['reason'])

    def test_stop_accepts_bom_on_stdin(self):
        raw = json.dumps(self.request('posta kutusunu kontrol et')).encode('utf-8-sig')
        done = subprocess.run([sys.executable, SCRIPT, 'stop', '--durum', self.root, '--kurallar', self.rules],
                              input=raw, capture_output=True, env=isolated_env(self.root), timeout=15)
        self.assertEqual((done.returncode, done.stderr), (0, b''))
        self.assertEqual(json.loads(done.stdout)['decision'], 'block')


if __name__ == '__main__':
    unittest.main()
