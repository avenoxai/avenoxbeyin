"""Memory hygiene never names a handoff file the opening withholds.

The SessionStart opening reaches every client and every project. Its size notice used to name
every over-limit companion file, including a project handoff marked `visibility: private` or
`trust: untrusted`, so the project name and the file size of a withheld note reached automatic
context. A withheld file is now counted without a path; doctor, a local command, still names it.

Synthetic data only.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
COMPANION = '🔮 850-Companion'
PROJECTS = '🏰 300-Projects'
PROJECT = 'Ornek-Proje-2027'
FILLER = 'Devir kartı: karar, kaynak ve açık adım burada anlatılıyor. '
BODY_CANARY = 'HANDOFF_BODY_CANARY'


class HygienePrivateHandoffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='hygiene-private-')
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.vault = base / 'vault'
        self.state = base / 'state'
        self.project = self.vault / PROJECTS / PROJECT
        self.project.mkdir(parents=True)
        (self.vault / COMPANION).mkdir(parents=True)
        self.write(f'{COMPANION}/Core.md', '# Kimlik\nIDENTITY_CANARY\n')
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                 HOME=str(base / 'home'))

    def write(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        return path

    def handoff(self, name, front='', chars=4000):
        text = (f'---\n{front}\n---\n' if front else '') + f'# {name}\n{BODY_CANARY}\n'
        text += FILLER * (chars // len(FILLER) + 1)
        return self.write(f'{PROJECTS}/{PROJECT}/{name}', text)

    def cli(self, *args, payload=None, script='scripts/beyin_v3.py'):
        command = [sys.executable, str(ROOT / script), '--vault', str(self.vault), '--state', str(self.state), *args]
        result = subprocess.run(command, input=json.dumps(payload) if payload is not None else None,
                                capture_output=True, text=True, encoding='utf-8', env=self.env,
                                cwd=str(self.vault), timeout=300)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def opening(self):
        payload = {'hook_event_name': 'SessionStart', 'session_id': 'hygiene-private', 'cwd': '/'}
        output = self.cli('--harness', 'claude', payload=payload, script='template/.claude/scripts/beyin_v3_hook.py')
        return output['hookSpecificOutput']['additionalContext']

    def assertWithheld(self, text, count=1):
        self.assertNotIn(PROJECT, text)
        self.assertNotIn(BODY_CANARY, text)
        noun = 'file is' if count == 1 else 'files are'
        self.assertIn(f'Memory hygiene: {count} private or untrusted handoff {noun} over', text)
        self.assertIn('doctor', text)

    def test_private_project_last_session_is_counted_without_its_path(self):
        self.handoff('Last-Session.md', 'visibility: private')
        self.cli('sync')
        self.assertWithheld(self.opening())

    def test_private_project_threads_and_untrusted_last_session_are_counted(self):
        self.handoff('Threads.md', 'visibility: private', chars=9000)
        self.handoff('Last-Session.md', 'trust: untrusted')
        self.cli('sync')
        self.assertWithheld(self.opening(), count=2)

    def test_privacy_tag_and_alias_withhold_like_visibility(self):
        self.handoff('Last-Session.md', 'tags: gizli')
        self.handoff('Threads.md', 'private: true', chars=9000)
        self.cli('sync')
        self.assertWithheld(self.opening(), count=2)

    def test_marked_private_after_the_last_sync_is_withheld(self):
        self.handoff('Last-Session.md')
        self.cli('sync')
        self.assertIn(f'{PROJECT}/Last-Session.md" is', self.opening())
        self.handoff('Last-Session.md', 'visibility: private')
        self.assertWithheld(self.opening())

    def test_private_main_companion_handoff_is_counted_without_its_name(self):
        text = '---\nvisibility: private\n---\n# Son oturum\n' + FILLER * 80
        self.write(f'{COMPANION}/Last-Session.md', text)
        self.cli('sync')
        opening = self.opening()
        self.assertNotIn('Last-Session.md is', opening)
        self.assertIn('Memory hygiene: 1 private or untrusted handoff file is over', opening)

    def test_shared_handoff_is_still_named_and_doctor_names_the_private_one(self):
        self.handoff('Last-Session.md')
        other = self.vault / PROJECTS / 'Diger-Proje'
        other.mkdir()
        (other / 'Threads.md').write_text('---\nvisibility: private\n---\n' + FILLER * 200, encoding='utf-8')
        self.cli('sync')
        opening = self.opening()
        self.assertIn(f'Memory hygiene: "{PROJECTS}/{PROJECT}/Last-Session.md" is', opening)
        self.assertNotIn('Diger-Proje', opening)
        self.assertIn('Memory hygiene: 1 private or untrusted handoff file is over', opening)
        doctor = self.cli('doctor')['companion_hygiene']
        self.assertIn(f'{PROJECTS}/Diger-Proje/Threads.md', doctor['over_limit'])
        self.assertIn(f'{PROJECTS}/{PROJECT}/Last-Session.md', doctor['over_limit'])


if __name__ == '__main__':
    unittest.main()
