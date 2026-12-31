"""The installed hook identifies its client by a name receipt accepts."""
import hashlib
import json
from pathlib import Path
import re
import runpy
import sys
import unittest

from v3_in_process import run_here
from v3_package_helpers import ROOT, ScratchDirectory, isolated_env, install, patient_install

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion
from beyin_v3 import MemoryStore
from beyin_v3_hook import HARNESSES

HEADER = r'Receipt session=[0-9a-f]{24}; now=[^;]+; --harness (\S+)\.\n'


class InstalledHook(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(ScratchDirectory())).resolve()
        cls.vault, cls.state = root / 'vault', root / 'state'
        cls.vault.mkdir()
        cls.env = isolated_env(root / 'home')
        install(cls.vault, cls.state, cls.env).check_returncode()
        patient_install(cls.vault)
        (cls.vault / 'notes').mkdir(exist_ok=True)
        (cls.vault / 'notes/calibration.md').write_bytes(
            b'# Nebula\nNebula calibration uses quartz. SYNTHETIC_CLOCK_SOURCE\n')
        run_here(cls.vault / 'beyin.py', ['sync'], cls.vault, cls.env).check_returncode()

    def context(self, harness, event, prompt='', bridge=False, **fields):
        cwd = self.vault.parent / 'project' if bridge else self.vault
        cwd.mkdir(exist_ok=True)
        script = 'beyin_v3_bridge.py' if bridge else 'beyin_v3_hook.py'
        args = ['--vault', self.vault, '--state', self.state, '--harness', harness]
        if bridge:
            args.extend(['--project-root', cwd])
        session = harness + '-' + event
        data = dict(hook_event_name=event, session_id=session, conversationId=session, cwd=str(cwd), prompt=prompt)
        result = run_here(self.vault / '.claude/scripts' / script, args, cwd, self.env, dict(data, **fields))
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        if 'injectSteps' in output:
            return output['injectSteps'][0]['ephemeralMessage']
        return output.get('hookSpecificOutput', {}).get('additionalContext', '')


class HookClientHeaderTest(InstalledHook):
    def test_every_hook_client_is_a_name_receipt_accepts(self):
        choices = runpy.run_path(str(ROOT / 'scripts/beyin_v3.py'))['RECEIPT_HARNESSES']
        self.assertEqual(set(companion.HOOK_CLIENTS), set(HARNESSES))
        self.assertLessEqual(set(HARNESSES), set(choices))

    def test_opening_and_prompt_headers_name_the_installed_client(self):
        for harness in HARNESSES:
            events = [('SessionStart', '')]
            if harness != 'antigravity':  # its prompt retrieval arrives as PreInvocation
                events.append(('UserPromptSubmit', 'Nebula calibration quartz'))
            for event, prompt in events:
                with self.subTest(harness=harness, event=event):
                    text = self.context(harness, event, prompt)
                    self.assertEqual(re.findall(HEADER, text), [harness])
                    session = hashlib.sha256((harness + '-' + event).encode()).hexdigest()[:24]
                    self.assertIn('Receipt session=' + session + ';', text)

    def test_unrecognised_client_keeps_the_placeholder(self):
        store = MemoryStore(self.state, self.vault)
        self.addCleanup(store.close)
        for harness in ('someclient', '', None, 'claude; rm -rf /'):
            with self.subTest(harness=harness):
                text = companion.context(store, 5000, '0' * 24, harness)
                self.assertEqual(re.findall(HEADER, text), ['CLIENT'])
                # Keep the pre-clock allowance for both lines, including this 24-character session.
                self.assertLessEqual(sum(map(len, text.splitlines(keepends=True)[:2])), 177)


if __name__ == '__main__':
    unittest.main()
