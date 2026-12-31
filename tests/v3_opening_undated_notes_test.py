"""A session opening does not carry the same arbitrary old notes every day.

The opening adds the notes with the newest `updated_at`. Plain Obsidian notes have no such field; they
were ordered by the hash of their path, so three unrelated notes opened every session for good.
"""
import json
import tempfile
import unittest
from pathlib import Path

from v3_in_process import beyin_here, run_here
from v3_package_helpers import install, isolated_env, run_python


class OpeningUndatedNotesTest(unittest.TestCase):
    def test_plain_undated_notes_do_not_open_a_session(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-undated-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        vault, state = root / 'vault', root / 'state'
        (vault / 'Ev').mkdir(parents=True)
        for number in range(12):
            (vault / 'Ev' / f'not {number}.md').write_text(f'TARİHSİZ {number} eski fatura.\n', encoding='utf-8')
        (vault / 'Ev' / 'dün.md').write_text('---\nupdated: 2026-01-02\n---\nTARİHLİ not.\n', encoding='utf-8')
        (vault / 'tasks').mkdir()
        (vault / 'tasks' / 'fatura.md').write_text(
            '---\nstatus: active\ndue_at: 2026-01-01\n---\nGÖREV faturayı yatır.\n', encoding='utf-8')
        (vault / 'Ev' / 'bekleyen.md').write_text('---\nstatus: waiting\n---\nBEKLEYEN usta cevabı.\n', encoding='utf-8')
        env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        done = install(vault, state, env)
        self.assertEqual(done.returncode, 0, done.stderr)
        synced = beyin_here(vault, env, 'sync')
        self.assertEqual(synced.returncode, 0, synced.stderr)
        payload = {'hook_event_name': 'SessionStart', 'source': 'startup', 'session_id': 'x', 'cwd': str(vault)}
        opened = run_here(vault / '.claude/scripts/beyin_v3_hook.py',
                          ['--vault', vault, '--state', state, '--harness', 'claude'], vault, env,
                          payload=payload)
        text = json.loads(opened.stdout)['hookSpecificOutput']['additionalContext']
        self.assertIn('TARİHLİ', text)
        self.assertIn('GÖREV', text)
        self.assertIn('BEKLEYEN', text)
        self.assertNotIn('TARİHSİZ', text)


if __name__ == '__main__':
    unittest.main()
