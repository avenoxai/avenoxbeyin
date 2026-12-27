import v3_yakala_ajan_test as ajan_test
from v3_yakala_ajan_test import AgentFiles, yakala

class AgentBreakawayRefusalTest(AgentFiles):
    def test_only_windows_breakaway_denial_points_to_refreshing_the_listener(self):
        denied = OSError(13, 'Access is denied')
        denied.winerror = 5
        self.configure()
        for error in (denied, PermissionError(13, 'denied'), FileNotFoundError()):
            self.spawned.side_effect = error
            text = 'İncelenecek metin ' + type(error).__name__
            result, job, _ = self.queued(text=text)
            card = yakala.find_card(self.vault, job['card_id'], self.state)
            self.assertEqual((result['status'], job['state'], card['meta']['durum']),
                             ('ajan_baslatilamadi', 'failed', 'hata'))
            for msg in (result['hata'], card['meta']['ajan_notu']):
                self.assertEqual('yakala kur' in msg, error is denied)
            self.assertIn(text, card['body'])

class AgentDisabledShortcutTest(AgentFiles):
    popup = ajan_test.AgentPopupTest.popup  # the fake Tk popup, without re-running that class's tests

    def test_disabled_hint_only_before_close(self):
        ctrl, esc = '<Control-Return>', '<Escape>'
        for first, second in ((ctrl, esc), (esc, ctrl)):
            result, root = self.popup([('type', 'Bu yalnızca yazılan metin.'), ('key', first), ('key', second)])
            self.assertEqual((result['status'], root.key_results[ctrl]), ('vazgecildi', 'break'))
            labels = [item.get('text') for item in root.canvas.items.values()]
            self.assertEqual(any('Ajan kapalı' in (s or '') for s in labels), first == ctrl)
            self.assertEqual(yakala.pending(self.vault, self.state), 0)
            self.spawned.assert_not_called()
