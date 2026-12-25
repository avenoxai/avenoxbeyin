"""OpenBot bridge multi-file commit rollback must isolate per-file conflicts and backup cleanup."""
from __future__ import annotations

from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_openbot as openbot


class OpenBotRollbackIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='beyin-openbot-rb-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vault = self.tmp / 'vault'
        self.state = self.tmp / 'state'
        self.ws1 = self.tmp / 'ws1'
        self.ws2 = self.tmp / 'ws2'
        self.ws3 = self.tmp / 'ws3'
        for folder in (self.vault, self.state, self.ws1, self.ws2, self.ws3):
            folder.mkdir(parents=True)
        (self.vault / '.beyin-runtime.json').write_text('{}', encoding='utf-8')
        self.agents1 = self.ws1 / 'AGENTS.md'
        self.agents2 = self.ws2 / 'AGENTS.md'
        self.agents3 = self.ws3 / 'AGENTS.md'
        self.agents1.write_text('# Workspace 1\n', encoding='utf-8')
        self.agents2.write_text('# Workspace 2\n', encoding='utf-8')
        self.agents3.write_text('# Workspace 3\n', encoding='utf-8')

    def test_conflict_on_later_file_still_rolls_back_earlier_unaffected_file(self):
        real_apply = openbot._apply
        applied_count = 0

        def flaky_apply(path, staged, recheck=None):
            nonlocal applied_count
            applied_count += 1
            if path == self.agents3:
                # Simulate a concurrent user edit to ws2's AGENTS.md before ws3 fails.
                self.agents2.write_text('# User edited concurrently\n', encoding='utf-8')
                raise OSError('simulated failure on ws3')
            return real_apply(path, staged, recheck=recheck)

        with patch.object(openbot, '_apply', side_effect=flaky_apply):
            with self.assertRaises(ValueError) as ctx:
                openbot.install_openbot_bridge(
                    self.vault, self.state, [self.ws1, self.ws2, self.ws3], home=self.tmp / 'home'
                )

        self.assertIn('Concurrent workspace edit', str(ctx.exception))
        # ws1 was untouched by any concurrent edit: it must be restored cleanly.
        self.assertEqual(self.agents1.read_text(encoding='utf-8'), '# Workspace 1\n')
        # ws2 had a concurrent edit: it must NOT be overwritten and its backup must be preserved.
        self.assertEqual(self.agents2.read_text(encoding='utf-8'), '# User edited concurrently\n')
        self.assertTrue((self.ws2 / 'AGENTS.md.bak').is_file())
        # ws1's backup is no longer needed after successful restore.
        self.assertFalse((self.ws1 / 'AGENTS.md.bak').exists())
        # ws3 was never applied: its backup must be removed.
        self.assertFalse((self.ws3 / 'AGENTS.md.bak').exists())


if __name__ == '__main__':
    unittest.main()
