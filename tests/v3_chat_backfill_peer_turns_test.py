"""Cross-session peer messages and idle notices are not human turns in chat-trace backfill."""
from pathlib import Path
import sys
import unittest

from v3_chat_backfill_test import BackfillFixture, Transcript, h

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'template/.claude/scripts') not in sys.path:
    sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))


class BackfillPeerTurnsTest(BackfillFixture):
    def test_peer_only_session_is_empty_not_pending(self):
        peer_only = Transcript('66666666-aaaa-4aaa-8aaa-000000000006', self.vault, '2026-10-03')
        peer_only.user('<cross-session-message from="worker-1">\nRapor hazır.\n</cross-session-message>')
        peer_only.assistant('Aldım.')
        peer_only.user("[Cross-session idle notice] Session worker-1 is idle; check if your user's earlier request calls for it.")
        peer_only.assistant('Bekliyorum.')
        saved = peer_only.save(self.folder, self.base + 500)
        sid = h(saved.stem)

        self.trace.configure(self.state, True)
        dry = self.plan()
        self.assertNotIn(sid, [item['session'] for item in dry['pending']])
        with self.assertRaisesRegex(ValueError, 'no human turn'):
            self.backfill.show(self.vault, self.state, sid)

    def test_peer_message_with_opt_out_does_not_suppress_human_session(self):
        mixed = Transcript('77777777-aaaa-4aaa-8aaa-000000000007', self.vault, '2026-10-04')
        mixed.user('<cross-session-message from="worker-2">\nNot: [kaydetme] etiketi test edildi.\n</cross-session-message>')
        mixed.assistant('Peer iletisi alındı.')
        mixed.user('Sürüm takvimini cuma gününe sabitleyelim.')
        mixed.assistant('Tamam, cuma olarak not edildi.')
        saved = mixed.save(self.folder, self.base + 600)
        sid = h(saved.stem)

        self.trace.configure(self.state, True)
        shown = self.backfill.show(self.vault, self.state, sid)
        user_texts = [msg['text'] for msg in shown['messages'] if msg['role'] == 'user']
        self.assertEqual(user_texts, ['Sürüm takvimini cuma gününe sabitleyelim.'])

    def test_negative_control_human_quoting_peer_message_still_counts(self):
        quoted = Transcript('88888888-aaaa-4aaa-8aaa-000000000008', self.vault, '2026-10-05')
        quoted.user('<cross-session-message from="worker-3">\nÖzet bitti.\n</cross-session-message>\nBunu kontrol eder misin?')
        quoted.assistant('Kontrol ettim.')
        saved = quoted.save(self.folder, self.base + 700)
        sid = h(saved.stem)

        self.trace.configure(self.state, True)
        shown = self.backfill.show(self.vault, self.state, sid)
        user_texts = [msg['text'] for msg in shown['messages'] if msg['role'] == 'user']
        self.assertEqual(len(user_texts), 1)
        self.assertIn('Bunu kontrol eder misin?', user_texts[0])


if __name__ == '__main__':
    unittest.main()
