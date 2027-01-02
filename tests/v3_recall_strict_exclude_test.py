"""A "where were we" question leaves out the folders the user excluded in retrieval.json (#4324)."""
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_hook as hook
import beyin_v3_sync as sync

HANDOFF = 'Devir: ölçü alındı, sıradaki adım sipariş.'
RECALL = 'Pergola işinde nerede kalmıştık'
OPEN, OLD, DAY = 'notes/pergola.md', 'Arsiv/Oturumlar/pergola-eski.md', 'daily/2026-12-20.md'


class RecallStrictExcludeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.write('Companion/Last-Session.md', f'# Son oturum\n\n## 2026-12-20 10:00 · bahçe · abcdef12\n{HANDOFF}\n')
        self.write('Companion/Core.md', '# Kimlik\nKısa ve açık konuşur.\n')
        self.write(OPEN, 'Pergola teklifi 62 bin lira, ahşap seçildi.\n')
        self.write(OLD, 'Pergola teklifi 90 bin lira idi.\n')
        self.write(DAY, 'Pergola teklifi konusunda moralim bozuk.\n')
        self.turn = 0

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def related(self, settings, prompt=RECALL):
        """The notes the real prompt hook adds to a new session, in order."""
        self.assertEqual(sync.SyncEngine(self.vault, self.state).sync()['status'], 'succeeded')
        (self.state / 'retrieval.json').write_text(json.dumps(settings), encoding='utf-8')
        self.turn += 1
        payload = dict(hook_event_name='UserPromptSubmit', session_id=f's{self.turn}', event_id=f'e{self.turn}',
                       prompt=prompt, cwd=str(self.vault))
        argv, output = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude'], io.StringIO()
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                patch.object(sys, 'stdout', output):
            hook.main()
        text = json.loads(output.getvalue())['hookSpecificOutput']['additionalContext']
        self.assertIn(HANDOFF, text)
        return re.findall(r'\[Related source: ([^\]]+)\]', text)

    def test_excluded_folders_stay_out_and_the_defaults_stay_as_they_were(self):
        for settings, found in (({}, {OPEN, OLD, DAY}),
                                ({'strict_exclude': ['Arsiv/Oturumlar/', 'daily/']}, {OPEN}),
                                ({'strict_exclude': ['ARSİV\\oturumlar/']}, {OPEN, DAY}),
                                ({'strict_exclude': ['Arsiv/', 'daily/'], 'strict_keep': [OLD]}, {OPEN, OLD})):
            with self.subTest(settings):
                self.assertEqual(set(self.related(settings)), found)

    def test_a_folder_name_in_decomposed_unicode_is_the_same_folder(self):
        self.write(unicodedata.normalize('NFD', 'Arşiv Öğeleri/pergola.md'), 'Pergola teklifi 80 bin lira idi.\n')
        self.assertEqual(set(self.related({'strict_exclude': ['Arşiv Öğeleri/']})), {OPEN, OLD, DAY})

    def test_excluded_notes_do_not_take_the_place_of_the_others(self):
        for number in range(12):
            self.write(f'Arsiv/Oturumlar/pergola-{number}.md', f'# Pergola işi\n\nPergola pergola pergola, {number}. görüşme.\n')
        self.assertEqual(self.related({'strict_exclude': ['Arsiv/', 'daily/']}), [OPEN])


if __name__ == '__main__':
    unittest.main()
