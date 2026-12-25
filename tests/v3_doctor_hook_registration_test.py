"""Doctor reports a client whose hook registration was deleted, and only that client."""
import base64
import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest

from tests.v3_package_helpers import install, isolated_env, run_python

CLAUDE, CODEX, AGENTS = '.claude/settings.local.json', '.codex/hooks.json', '.agents/hooks.json'
KEY = 'hook_registrations_missing'


def edited(text, change):
    """A hook file with its commands changed, also inside a Windows -EncodedCommand."""
    def encoded(match):
        script = change(base64.b64decode(match[2]).decode('utf-16le'))
        return match[1] + base64.b64encode(script.encode('utf-16le')).decode('ascii')
    return re.sub(r'(-EncodedCommand )([A-Za-z0-9+/=]+)', encoded, change(text))


def as_bridge(command):
    return command.replace('beyin_v3_hook.py', 'beyin_v3_bridge.py')


def with_project_root(command):
    if "'--vault'" in command:  # PowerShell
        return command.replace("'--vault'", "'--project-root' '/x/beyin_v3_ornek' '--vault'")
    return command.replace('--vault', '--project-root /x/beyin_v3_ornek --vault')


class DoctorHookRegistrationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-doctor-hook-registration-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state, self.home = self.root / 'vault', self.root / 'state', self.root / 'home'
        self.vault.mkdir()
        self.env = isolated_env(self.home)
        self.install()

    def install(self):
        done = install(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def run_beyin(self, *args):
        done = run_python(self.vault / 'beyin.py', args, self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return done.stdout.decode('utf-8')

    def doctor(self):
        return json.loads(self.run_beyin('doctor', '--json'))

    def observe(self, *clients):
        folder = self.state / 'hook-done'
        folder.mkdir(parents=True, exist_ok=True)
        for client in clients:
            key = hashlib.sha256(f'{client}:SessionStart'.encode('utf-8')).hexdigest()
            (folder / f'{key}.json').write_text(json.dumps(
                {'harness': client, 'event': 'SessionStart', 'session': 'synthetic', 'at': 1}), encoding='utf-8')

    def missing(self):
        return [(row['client'], row['reason']) for row in self.doctor().get(KEY, [])]

    def assert_moved_away_is_healthy(self, name):
        kept = (self.vault / name).rename(self.vault / (name + '.tasindi'))
        self.assertEqual([row['path'] for row in self.doctor()['katman']['degisen_yonetilen']], [])
        kept.rename(self.vault / name)

    def test_a_deleted_registration_is_reported_and_the_advice_restores_it(self):
        for name in (CLAUDE, CODEX, AGENTS):
            (self.vault / name).write_text('{}', encoding='utf-8')
        self.assertNotIn(KEY, self.doctor())  # no client has worked here
        self.observe('claude', 'codex', 'antigravity')
        (self.vault / CLAUDE).unlink()
        report = self.doctor()
        self.assertEqual(report['status'], 'needs_attention')
        self.assertEqual([(row['client'], row['file'], row['part'], row['reason']) for row in report[KEY]],
                         [('claude', CLAUDE, 'hooks/claude', 'deleted'), ('codex', CODEX, 'hooks/codex', 'removed'),
                          ('antigravity', AGENTS, 'harnesses/antigravity', 'removed')])
        self.assertEqual(report['katman']['degisen_yonetilen'], [])  # one deleted file is one problem, not two
        human = self.run_beyin('doctor', '--human')
        for name in (CLAUDE, CODEX):  # one line each, with the command that puts the entries back
            lines = [line for line in human.splitlines() if name in line and 'kaydı silinmiş' in line]
            self.assertEqual(len(lines), 1, human)
            self.assertIn('beyin.py hook-reconcile', lines[0])
        self.assertIn('--exclude-component harnesses/antigravity', human)
        # The user's own dispatcher may still start Beyin: no certain claim, and its value is named.
        self.assertIn('otomatik bağlam gelmeyebilir, oturumlar izlenmeyebilir', human)
        self.assertIn('hooks/codex için "off", kendi kancanız Beyin\'i çağırıyorsa "replaced"', human)
        self.assertNotIn('Her şey yolunda', human)
        self.assertIn('kanca kaydı eksik', next(line for line in human.splitlines() if line.startswith('claude: ')))
        # The printed way back: move the two files that are still there, run the installer again.
        for name in (CODEX, AGENTS):
            (self.vault / name).rename(self.vault / (name + '.eski'))
        self.install()
        self.assertEqual(self.missing(), [])

    def test_a_registration_that_was_moved_or_switched_off_is_silent(self):
        self.observe('claude', 'codex', 'antigravity')
        self.assertEqual(self.missing(), [])
        original = (self.vault / CLAUDE).read_text(encoding='utf-8')
        # The shared Claude settings file, also with a wrapped command.
        (self.vault / CLAUDE).write_text('{}', encoding='utf-8')
        self.assertEqual(self.missing(), [('claude', 'removed')])
        shared = self.vault / '.claude/settings.json'
        before = shared.read_bytes() if shared.exists() else None
        shared.write_text(original, encoding='utf-8')
        self.assertEqual(self.missing(), [])
        self.assert_moved_away_is_healthy(CLAUDE)
        shared.unlink() if before is None else shared.write_bytes(before)
        # The home folder, for this vault only.
        for client, name, target in (('claude', CLAUDE, '.claude/settings.json'),
                                     ('codex', CODEX, '.codex/hooks.json'),
                                     ('antigravity', AGENTS, '.gemini/config/hooks.json')):
            with self.subTest(client):
                if client != 'claude':
                    original = (self.vault / name).read_text(encoding='utf-8')
                    (self.vault / name).write_text('{}', encoding='utf-8')
                self.assertIn((client, 'removed'), self.missing())
                path = self.home / target
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(original, encoding='utf-8')
                self.assertNotIn((client, 'removed'), self.missing())
                self.assert_moved_away_is_healthy(name)
                # The bridge serves other projects, never the vault: it does not replace the vault's own hook.
                bridge = edited(original, as_bridge)
                self.assertNotEqual(bridge, original)
                path.write_text(bridge, encoding='utf-8')
                self.assertIn((client, 'removed'), self.missing())
                path.write_text(edited(bridge, with_project_root), encoding='utf-8')
                self.assertIn((client, 'removed'), self.missing())
                # Settings that cannot be read say nothing about a file that is gone: it stays reported.
                path.write_text('{bozuk', encoding='utf-8')
                gone = (self.vault / name).rename(self.vault / (name + '.tasindi'))
                self.assertEqual([row['path'] for row in self.doctor()['katman']['degisen_yonetilen']], [name])
                gone.rename(self.vault / name)
                path.write_text('{}', encoding='utf-8')
                self.assertIn((client, 'removed'), self.missing())
        # The user's own decisions.
        (self.vault / '.beyin-parts.json').write_text(json.dumps(
            {'version': 1, 'parts': {'hooks/claude': 'replaced', 'hooks/codex': 'off'}}), encoding='utf-8')
        self.assertEqual(self.missing(), [('antigravity', 'removed')])
        (self.vault / '.beyin-exclusions.json').write_text(json.dumps(
            {'excluded_components': ['harnesses/antigravity']}), encoding='utf-8')
        self.assertEqual(self.missing(), [])

    def test_an_unreadable_hook_file_stays_the_other_check_s_finding(self):
        self.observe('claude')
        (self.vault / CLAUDE).write_text('{broken', encoding='utf-8')
        report = self.doctor()
        self.assertNotIn(KEY, report)
        self.assertEqual(report['hook_paths']['status'], 'stale')


if __name__ == '__main__':
    unittest.main()
