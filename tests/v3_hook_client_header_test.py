"""The installed hook identifies its client by a name receipt accepts."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_hook_test import HOOK
from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, isolated_env, patient_install

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion
import beyin_v3_launchers as launchers
import render_antigravity_hooks as antigravity
import render_codex_hooks as codex
from beyin_v3 import MemoryStore
from beyin_v3_hook import HARNESSES

HEADER = r'Receipt session=[0-9a-f]{24}; now=[^;]+; --harness (\S+)\.\n'
CLOCK = r'now=(\d{4}-\d{2}-\d{2} \d{2}:\d{2} [+-]\d{4});'


class InstalledHook(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(ScratchDirectory())).resolve()
        cls.vault, cls.state = root / 'vault', root / 'state'
        cls.vault.mkdir()
        cls.env = isolated_env(root / 'home')
        install_here(cls.vault, cls.state, cls.env, cwd=cls.vault, repeated=False).check_returncode()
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


class HookClockTest(InstalledHook):
    def test_installed_context_uses_system_clock(self):
        for harness in ('claude', 'codex'):
            for event, prompt, bridge in [('SessionStart', '', False), ('SessionStart', '', True),
                                          ('UserPromptSubmit', 'son oturum', False),
                                          ('UserPromptSubmit', 'Nebula calibration quartz', False)]:
                with self.subTest(harness=harness, event=event, prompt=prompt, bridge=bridge):
                    before = datetime.now().astimezone()
                    text = self.context(harness, event, prompt, bridge=bridge, now='2099-01-01 00:00 +0000')
                    after = datetime.now().astimezone()
                    stamp, = re.findall(CLOCK, text)
                    now = datetime.strptime(stamp, '%Y-%m-%d %H:%M %z')
                    self.assertIn(now.utcoffset(), (before.utcoffset(), after.utcoffset()))
                    self.assertLessEqual(before.replace(second=0, microsecond=0), now)
                    self.assertLessEqual(now, after)
                    self.assertNotIn('2099-01-01', text)
                    self.assertLessEqual(len(text), 1500 if bridge else 5000)
                    if bridge:
                        self.assertIn('harness=' + harness, text)
                    if 'Nebula' in prompt:
                        self.assertIn('SYNTHETIC_CLOCK_SOURCE', text)
        self.assertEqual(self.context('claude', 'UserPromptSubmit', 'zzqx_unmatched_98431'), '')

    def test_clock_handles_local_offsets(self):
        instants = [datetime(2026, 11, 9, 23, 59, tzinfo=timezone(timedelta(hours=5, minutes=45))),
                    datetime(2026, 11, 10, 0, 0, tzinfo=timezone(timedelta(hours=-3, minutes=-30))),
                    datetime(2026, 11, 10, 0, 1, tzinfo=timezone.utc)]
        with patch.object(companion, 'datetime', create=True) as clock:
            clock.now.return_value.astimezone.side_effect = instants
            for instant in instants:
                expected = 'Receipt session=synthetic; now=' + instant.strftime('%Y-%m-%d %H:%M %z') + '; '
                self.assertEqual(companion.receipt_header('synthetic'), expected)
            self.assertEqual(clock.now.call_count, len(instants))
            clock.now.return_value.astimezone.assert_called_with()


class HookVaultTildeTest(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = isolated_env(self.cwd / 'home')
        self.vault = self.cwd / 'home/kasa-user'
        self.vault.mkdir()

    def hook(self, state, client, event, *flags):
        args = ['--vault', '~/kasa-user', '--state', state, '--harness', client, '--event', event, *flags]
        done = run_here(HOOK, args, self.cwd, self.env, {'session_id': 'test-session-1'})
        self.assertFalse((self.cwd / '~').exists())
        return done

    def test_state_inside_tilde_vault_is_refused(self):
        (self.vault / 'state').mkdir()
        done = self.hook('~/kasa-user/state', 'claude', 'SessionStart')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(b'Runtime state must be outside vault', done.stderr)

    def test_hermes_receipt_gate_expands_tilde_vault(self):
        (self.vault.parent / 'state-user').mkdir()
        (self.vault / '.beyin-preferences.json').write_bytes(b'{"receipt_gate":true}')
        done = self.hook('~/state-user', 'hermes', 'Stop', '--hermes-receipt-gate')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(json.loads(done.stdout)['receipt_gate'])


class HookRendererInputTest(unittest.TestCase):
    def test_missing_python_executable_is_rejected(self):
        for executable in (None, ''):
            with self.subTest(executable=executable), patch.object(sys, 'executable', executable):
                with self.assertRaisesRegex(ValueError, 'python-executable-missing'):
                    launchers.plan_launchers('/unused-vault', {})

    def test_corrupt_or_unreadable_configuration_is_preserved(self):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory()))
        adapter = vault / '.claude/scripts/antigravity_hooks.py'
        adapter.parent.mkdir(parents=True)
        adapter.touch()
        for module, folder in ((antigravity, '.agents'), (codex, '.codex')):
            destination = vault / folder / 'hooks.json'
            destination.parent.mkdir()
            for raw in (b'{"user-hook": broken', b'\xff', b'[1, 2]'):
                with self.subTest(folder=folder, raw=raw):
                    destination.write_bytes(raw)
                    with self.assertRaises(ValueError):
                        module.write(vault, 'posix')
                    self.assertEqual(destination.read_bytes(), raw)
            with patch.object(Path, 'read_text', side_effect=PermissionError('test read denial')):
                with self.assertRaises(PermissionError):
                    module.write(vault, 'posix')
            self.assertEqual(destination.read_bytes(), raw)
            for bom in (b'', b'\xef\xbb\xbf'):
                with self.subTest(folder=folder, bom=bom):
                    destination.write_bytes(bom + b'{"user-key":{"keep":true}}')
                    module.write(vault, 'posix')
                    merged = destination.read_bytes()
                    self.assertFalse(merged.startswith(b'\xef\xbb\xbf'))
                    self.assertEqual(json.loads(merged)['user-key'], {'keep': True})


if __name__ == '__main__':
    unittest.main()
