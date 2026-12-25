"""Invariant 1 of docs/v3/PARTS.md, measured against the previous release itself.

A vault without .beyin-parts.json must get the hook files, rule files and plan fields the previous
release wrote. `explicit on == default` (tests/v3_hook_ownership_test.py) cannot show that: both
sides run the new code. Like the release workflow's intermediate baseline, this test takes the
previous release's tree from git and runs its own installer on the same vault path, so commands
(Windows encodings included) compare byte for byte. A shallow checkout without the tag skips it.

The documented exceptions (PARTS.md, invariant 1) are asserted as exactly what they are: a vault
where the user moved Beyin's handler or changed its timeout keeps that edit instead of having it
rebuilt or refused, and the plan gains its new fields while every older field keeps its value. The
human update preview of a vault that leaves every registration on reads as the previous one did.
Every Beyin command also carries the guard that ends it quietly once the hook script is gone (a
renamed vault), and the AGENTS.md block opens with a line that says where the user's own rules go:
the comparison takes exactly these two off and nothing else.
"""
import base64
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

from v3_package_helpers import ROOT, inherited_env, isolated_env

PREVIOUS = 'v3.26.0'
CLAUDE, CODEX, SHARED, CONFIG = ('.claude/settings.local.json', '.codex/hooks.json', '.claude/settings.json',
                                 '.codex/config.toml')
COMPARED = (CLAUDE, CODEX, SHARED, CONFIG, '.agents/hooks.json', '.kiro/hooks/beyin-v3.json', 'AGENTS.md', 'CLAUDE.md')
EVENTS = ('SessionStart', 'UserPromptSubmit', 'Stop', 'PostToolUse', 'PreCompact', 'SessionEnd')
# Plan fields the previous release did not have. Each is documented in PARTS.md.
NEW_PLAN_FIELDS = {'hook_ownership', 'diger_hooklar', 'diger_hooklar_notu'}
# Runtime modules added since; every plan writes them.
NEW_MODULES = {'.claude/scripts/beyin_v3_rehber.py'}
GONE_MODULES = {'.claude/scripts/beyin_v3_codex_sources.py'}  # #1255
RUNNER = '.claude/scripts/beyin_v3_hook.py'


POSIX_GUARD = re.compile(r"test -f (?P<script>'[^']*'|\S+) && exec (?P<command>\S+ (?P=script) .*) ; exit 0")
WINDOWS_GUARD = re.compile(r"if \(-not \(Test-Path -LiteralPath '(?:[^']|'')*' -PathType Leaf\)\) \{ exit 0 \}; ")


OWN_RULES_LINE = ('<!-- Kendi kurallar\u0131n\u0131 bu blo\u011fa de\u011fil, a\u015fa\u011f\u0131daki beyin-v3:end sat\u0131r\u0131n\u0131n alt\u0131na yaz: '
                  'blok her g\u00fcncellemede yenilenir. -->\n\n').encode()


def unguarded(raw):
    """The bytes of an installed hook file with the missing-script guard taken off every command."""
    def plain(value):
        if isinstance(value, dict):
            return {key: plain(item) for key, item in value.items()}
        if isinstance(value, list):
            return [plain(item) for item in value]
        if not isinstance(value, str):
            return value
        guarded = POSIX_GUARD.fullmatch(value)
        if guarded:
            return guarded['command']
        head, marker, payload = value.partition(' -EncodedCommand ')
        if not marker:
            return value
        script = WINDOWS_GUARD.sub('', base64.b64decode(payload).decode('utf-16le'), count=1)
        return head + marker + base64.b64encode(script.encode('utf-16le')).decode()
    return (json.dumps(plain(json.loads(raw)), ensure_ascii=False, indent=2) + '\n').encode()


def previous_release(target):
    git = shutil.which('git')
    if git is None:
        raise unittest.SkipTest('git is not available')
    done = subprocess.run([git, '-C', str(ROOT), 'archive', '--format=tar', PREVIOUS, 'scripts', 'template', 'VERSION'],
                          capture_output=True, timeout=120)
    if done.returncode:
        raise unittest.SkipTest(PREVIOUS + ' is not in this checkout (fetch its tag to run this comparison)')
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        archive.extractall(target, filter='data') if hasattr(tarfile, 'data_filter') else archive.extractall(target)
    return Path(target)


class PreviousReleaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='v3-hook-previous-release-')
        cls.old = previous_release(Path(cls.tmp.name) / 'previous')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-hook-previous-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        self.env = inherited_env(**isolated_env(self.base / 'home'))

    def seed(self):
        """The same starting vault for each release: the user's hooks on Beyin's events, a legacy
        entry in the shared settings and a Codex config of their own."""
        for path in (self.vault, self.state):
            if path.exists():
                shutil.rmtree(path)
        (self.vault / '.claude').mkdir(parents=True)
        (self.vault / '.codex').mkdir()
        (self.vault / 'note.md').write_text('# note\n', encoding='utf-8')
        groups = [{'hooks': [{'type': 'command', 'command': 'mine', 'timeout': 9}]}]
        hooks = json.dumps({'permissions': {'allow': ['Bash(ls)']}, 'hooks': dict.fromkeys(EVENTS, groups)}).encode()
        shared = {'hooks': {'SessionStart': [{'hooks': [{'type': 'command',
                                                         'command': '"$CLAUDE_PROJECT_DIR/.claude/hooks/session-start.sh"'}]},
                                             {'hooks': [{'type': 'command', 'command': 'shared-mine'}]}]}}
        for name, raw in ((CLAUDE, hooks), (CODEX, hooks), (SHARED, json.dumps(shared).encode()),
                          (CONFIG, b'# mine\n[features]\nhooks = false\n')):
            (self.vault / name).write_bytes(raw)

    def run_installer(self, root, *args):
        done = subprocess.run([sys.executable, str(root / 'scripts/install_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), '--version', '3.0.0', *args],
                              cwd=root, env=self.env, capture_output=True, timeout=300)
        return done.returncode, (json.loads(done.stdout) if done.returncode == 0
                                 else done.stderr.decode('utf-8', errors='replace'))

    def files(self):
        return {name: (self.vault / name).read_bytes() for name in COMPARED if (self.vault / name).exists()}

    def lifecycle(self, root, edit=None):
        """Plan, install, an optional user edit, reinstall and uninstall with one release."""
        self.seed()
        seen = {}
        code, seen['plan'] = self.run_installer(root, '--plan')
        self.assertEqual(code, 0, seen['plan'])
        self.assertEqual(self.run_installer(root)[0], 0)
        seen['installed'] = self.files()
        if edit is not None:
            for name in (CLAUDE, CODEX):
                path = self.vault / name
                data = json.loads(path.read_bytes())
                edit(data)
                path.write_bytes(json.dumps(data).encode())
        seen['reinstall'] = self.run_installer(root)
        seen['reinstalled'] = self.files()
        seen['uninstall'] = self.run_installer(root, '--uninstall')
        seen['uninstalled'] = self.files()
        return seen

    def test_untouched_vault_matches_the_previous_release(self):
        old, new = self.lifecycle(self.old), self.lifecycle(ROOT)
        for stage in ('installed', 'reinstalled', 'uninstalled'):
            with self.subTest(stage=stage):
                self.assertEqual(sorted(new[stage]), sorted(old[stage]))
                for name in old[stage]:
                    found = new[stage][name]
                    if stage != 'uninstalled' and name.endswith('.json'):
                        self.assertEqual(found == unguarded(found), name == SHARED, name)
                        found = unguarded(found)
                    if stage != 'uninstalled' and name == 'AGENTS.md':
                        self.assertEqual(found.count(OWN_RULES_LINE), 1)
                        found = found.replace(OWN_RULES_LINE, b'')
                    self.assertEqual(found, old[stage][name], name)
        self.assertEqual(new['reinstall'][0], old['reinstall'][0])
        # GitHub's Windows runners are elevated, a developer's shell usually is not (#1367).
        self.assertEqual(set(new['plan']) - set(old['plan']) - {'elevated_shell_warning'}, NEW_PLAN_FIELDS)
        for field, value in old['plan'].items():
            planned = new['plan'][field]
            if field == 'write':
                self.assertLessEqual(NEW_MODULES, set(planned))
                planned = [name for name in planned if name not in NEW_MODULES]
                self.assertEqual(GONE_MODULES & set(planned), set())
                value = [name for name in value if name not in GONE_MODULES]
            self.assertEqual(planned, value, field)

    def beyin(self, raw):
        def text(command):
            # On Windows the registration is powershell.exe -EncodedCommand; read its payload.
            marker = ' -EncodedCommand '
            if marker not in command:
                return command
            payload = base64.b64decode(command.split(marker, 1)[1].split()[0]).decode('utf-16le')
            return payload.replace('\\', '/')

        return [[h.get('timeout') for h in group['hooks'] if RUNNER in text(h['command'])]
                for group in json.loads(raw)['hooks']['Stop']]

    def test_an_edited_registration_differs_only_as_documented(self):
        def timeout(data):
            for groups in data['hooks'].values():
                groups[-1]['hooks'][0]['timeout'] = 47

        def first(data):
            for groups in data['hooks'].values():
                groups.insert(0, groups.pop())

        with self.subTest(edit='timeout'):
            old, new = self.lifecycle(self.old, timeout), self.lifecycle(ROOT, timeout)
            # The previous release refused the update: the timeout was part of the conflict check.
            self.assertNotEqual(old['reinstall'][0], 0)
            self.assertIn('Reinstall conflict', old['reinstall'][1])
            self.assertEqual(new['reinstall'][0], 0, new['reinstall'][1])
            self.assertEqual(self.beyin(new['reinstalled'][CLAUDE]), [[], [47]])
        with self.subTest(edit='order'):
            old, new = self.lifecycle(self.old, first), self.lifecycle(ROOT, first)
            # The previous release moved the handler back to the end; this one keeps its place.
            self.assertEqual(self.beyin(old['reinstalled'][CLAUDE]), [[], [5 if os.name != 'nt' else 20]])
            self.assertEqual(self.beyin(new['reinstalled'][CLAUDE]), [[5 if os.name != 'nt' else 20], []])
            self.assertEqual(new['uninstalled'], old['uninstalled'])

    def human(self, root, name):
        spec = importlib.util.spec_from_file_location(name, root / 'scripts/beyin_entry.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.human_result

    def test_update_preview_of_a_default_vault_reads_as_before(self):
        on = {'hooks/claude': {'state': 'on', 'files': {CLAUDE: 'register', SHARED: 'skip'}},
              'hooks/codex': {'state': 'on', 'files': {CODEX: 'register', CONFIG: 'enable'}}}
        preview = {'status': 'plan', 'current_version': '3.0.0', 'version': '3.0.1',
                   'files': {'.claude/scripts/beyin_v3.py': 'updated', CLAUDE: 'unchanged'},
                   'trust_review_files': [], 'trust_review_required': False}
        old = self.human(self.old, 'beyin_previous_entry')(dict(preview), 'update')
        new = self.human(ROOT, 'beyin_current_entry')
        self.assertEqual(new(dict(preview, hook_ownership=on), 'update'), old)
        replaced = dict(on, **{'hooks/codex': {'state': 'replaced', 'files': {CODEX: 'skip', CONFIG: 'skip'},
                                               'registered': {CODEX: ['Stop']}}})
        text = new(dict(preview, hook_ownership=replaced), 'update')
        self.assertNotIn('hooks/claude', text)
        self.assertIn('hooks/codex (replaced) ' + CODEX, text)
        self.assertIn('Beyin kaydı hala çalışıyor (Stop)', text)


if __name__ == '__main__':
    unittest.main()
