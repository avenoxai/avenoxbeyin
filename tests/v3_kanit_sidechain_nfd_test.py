import importlib.util
import json
from pathlib import Path
import tempfile
import unicodedata
import unittest


def _load_kanit():
    path = Path(__file__).resolve().parents[1] / 'extras' / 'kanit-denetcisi' / 'kanit.py'
    spec = importlib.util.spec_from_file_location('kanit_sidechain_nfd', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


kanit = _load_kanit()


class TestKanitSidechainAndNfd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.durum = self.root / 'durum'
        self.durum.mkdir()
        self.kurallar = self.root / 'kurallar.json'
        self.kurallar.write_text(
            json.dumps({
                'kurallar': [{
                    'ad': 'posta-kontrol',
                    'kanit': 'posta-kontrol',
                    'mod': 'engelle',
                    'niyet': [r'posta|mail\s+geldi\s+mi'],
                }],
            }, ensure_ascii=False),
            encoding='utf-8',
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _write_transcript(self, rows):
        p = self.root / 'session.jsonl'
        p.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n', encoding='utf-8')
        return p

    def test_sidechain_prompt_does_not_hide_user_request(self):
        transcript = self._write_transcript([
            {
                'type': 'user',
                'timestamp': '2026-12-25T10:00:00+00:00',
                'message': {'content': 'Mail geldi mi kontrol et'},
            },
            {
                'type': 'user',
                'isSidechain': True,
                'timestamp': '2026-12-25T10:00:05+00:00',
                'message': {'content': 'Alt gorev: dosyalari ozetle'},
            },
            {
                'type': 'assistant',
                'timestamp': '2026-12-25T10:00:10+00:00',
                'message': {'content': 'Tamam, ozetledim.'},
            },
        ])
        res = kanit.stop({'transcript_path': str(transcript), 'session_id': 's1'}, self.kurallar, self.durum)
        self.assertEqual(res.get('decision'), 'block')

    def test_nfd_turkish_request_matches_rule(self):
        nfd_request = unicodedata.normalize('NFD', 'MAİL GELDİ Mİ')
        transcript = self._write_transcript([
            {
                'type': 'user',
                'timestamp': '2026-12-25T10:00:00+00:00',
                'message': {'content': nfd_request},
            },
            {
                'type': 'assistant',
                'timestamp': '2026-12-25T10:00:05+00:00',
                'message': {'content': 'Yeni posta yok.'},
            },
        ])
        res = kanit.stop({'transcript_path': str(transcript), 'session_id': 's2'}, self.kurallar, self.durum)
        self.assertEqual(res.get('decision'), 'block')

    def test_kanit_bul_picks_newest_timestamp_not_last_line(self):
        (self.durum / kanit.KANIT_DOSYASI).write_text(
            '\n'.join([
                json.dumps({'zaman': '2026-12-25T10:01:00+00:00', 'ad': 'posta-kontrol', 'parcalar': {'Outlook': 'hata'}}),
                json.dumps({'zaman': '2026-12-25T10:00:30+00:00', 'ad': 'posta-kontrol', 'parcalar': {'Outlook': 'tamam'}}),
            ]) + '\n',
            encoding='utf-8',
        )
        transcript = self._write_transcript([
            {
                'type': 'user',
                'timestamp': '2026-12-25T10:00:00+00:00',
                'message': {'content': 'mail geldi mi'},
            },
            {
                'type': 'assistant',
                'timestamp': '2026-12-25T10:01:10+00:00',
                'message': {'content': 'Yeni posta yok.'},
            },
        ])
        res = kanit.stop({'transcript_path': str(transcript), 'session_id': 's3'}, self.kurallar, self.durum)
        self.assertEqual(res.get('decision'), 'block')
        self.assertIn('Outlook', res.get('reason', ''))

    def test_sidechain_assistant_does_not_mask_unreported_failed_part(self):
        (self.durum / kanit.KANIT_DOSYASI).write_text(
            json.dumps({
                'zaman': '2026-12-25T10:00:05+00:00',
                'ad': 'posta-kontrol',
                'parcalar': {'Gmail': 'tamam', 'Outlook': 'hata'},
            }) + '\n',
            encoding='utf-8',
        )
        transcript = self._write_transcript([
            {
                'type': 'user',
                'timestamp': '2026-12-25T10:00:00+00:00',
                'message': {'content': 'mail geldi mi'},
            },
            {
                'type': 'assistant',
                'isSidechain': True,
                'timestamp': '2026-12-25T10:00:07+00:00',
                'message': {'content': 'Outlook baglanti hatasi'},
            },
            {
                'type': 'assistant',
                'timestamp': '2026-12-25T10:00:10+00:00',
                'message': {'content': 'Yeni mail yok.'},
            },
        ])
        res = kanit.stop({'transcript_path': str(transcript), 'session_id': 's4'}, self.kurallar, self.durum)
        self.assertEqual(res.get('decision'), 'block')
        self.assertIn('Outlook', res.get('reason', ''))

    def test_sidechain_queued_command_is_ignored(self):
        transcript = self._write_transcript([
            {
                'type': 'user',
                'timestamp': '2026-12-25T10:00:00+00:00',
                'message': {'content': 'dosyalari ozetle'},
            },
            {
                'type': 'attachment',
                'isSidechain': True,
                'timestamp': '2026-12-25T10:00:05+00:00',
                'attachment': {
                    'type': 'queued_command',
                    'prompt': 'mail geldi mi',
                    'origin': {'kind': 'human'},
                },
            },
            {
                'type': 'assistant',
                'timestamp': '2026-12-25T10:00:10+00:00',
                'message': {'content': 'Tamam, ozetledim.'},
            },
        ])
        res = kanit.stop({'transcript_path': str(transcript), 'session_id': 's5'}, self.kurallar, self.durum)
        self.assertEqual(res, {})


if __name__ == '__main__':
    unittest.main()
