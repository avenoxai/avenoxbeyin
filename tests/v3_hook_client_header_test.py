"""The hook's context header names the client it runs for; synthetic installed vaults only."""
import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import HANG_GUARD, inherited_env, install, patient_install

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3_companion as companion
from beyin_v3 import MemoryStore

HEADER = r'Receipt session=[0-9a-f]{24}; now=[^;]+; --harness (\S+)\.\n'


def literal_tuple(path, matches):
    """The one literal tuple in `path` that `matches` picks, read from the source."""
    found = [node for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))) if matches(node)]
    assert len(found) == 1, (path, len(found))
    return ast.literal_eval(found[0].value)


def hook_choices():
    def is_harness_argument(node):
        return (isinstance(node, ast.keyword) and node.arg == 'choices' and isinstance(node.value, ast.Tuple)
                and {'kiro', 'omp'} <= set(ast.literal_eval(node.value)))
    return literal_tuple(SCRIPTS / 'beyin_v3_hook_main.py', is_harness_argument)


def receipt_choices():
    def is_assignment(node):
        return (isinstance(node, ast.Assign)
                and any(getattr(target, 'id', None) == 'RECEIPT_HARNESSES' for target in node.targets))
    return literal_tuple(ROOT / 'scripts/beyin_v3.py', is_assignment)


class HookClientHeaderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='hook-client-')
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cls.vault, cls.state, home = root / 'vault', root / 'state', root / 'home'
        cls.vault.mkdir()
        home.mkdir()
        cls.env = inherited_env(HOME=str(home), USERPROFILE=str(home), XDG_STATE_HOME=str(home / 'state'),
                                BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        install(cls.vault, cls.state, cls.env).check_returncode()
        patient_install(cls.vault)
        (cls.vault / 'notes').mkdir(exist_ok=True)
        (cls.vault / 'notes/calibration.md').write_text('# Nebula\nNebula calibration uses quartz.\n',
                                                        encoding='utf-8')
        subprocess.run([sys.executable, str(cls.vault / 'beyin.py'), 'sync'], cwd=cls.vault, env=cls.env,
                       capture_output=True, timeout=HANG_GUARD).check_returncode()

    def context(self, harness, event, prompt=''):
        session = harness + '-' + event
        payload = dict(hook_event_name=event, session_id=session, conversationId=session, cwd=str(self.vault),
                       prompt=prompt)
        result = subprocess.run(
            [sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(self.vault),
             '--state', str(self.state), '--harness', harness],
            input=json.dumps(payload), cwd=self.vault, env=self.env, capture_output=True, text=True,
            encoding='utf-8', timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        if 'injectSteps' in output:  # Antigravity
            return output['injectSteps'][0]['ephemeralMessage']
        return output['hookSpecificOutput']['additionalContext']

    def test_every_hook_client_is_a_name_receipt_accepts(self):
        self.assertEqual(set(companion.HOOK_CLIENTS), set(hook_choices()))
        self.assertLessEqual(set(companion.HOOK_CLIENTS), set(receipt_choices()))

    def test_opening_and_prompt_headers_name_the_installed_client(self):
        for harness in hook_choices():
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


if __name__ == '__main__':
    unittest.main()
