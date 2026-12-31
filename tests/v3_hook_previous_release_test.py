"""Compare ownership defaults with the real 3.26 installer on the same vault path."""
import base64
import runpy
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import unittest

from v3_hook_ownership_test import CLAUDE, CODEX, CONFIG, EVENTS, RUNNER, SHARED, command_text
from v3_package_helpers import ROOT, ScratchDirectory, isolated_env
from v3_in_process import run_here

PREVIOUS = 'v3.26.0'
COMPARED = (CLAUDE, CODEX, SHARED, CONFIG, '.agents/hooks.json', '.kiro/hooks/beyin-v3.json', 'AGENTS.md', 'CLAUDE.md')
# Plan fields the previous release did not have. Each is documented in PARTS.md.
NEW_PLAN_FIELDS = {'hook_ownership', 'diger_hooklar', 'diger_hooklar_notu'}
# Runtime modules and skills added since; every plan writes them.
NEW_MODULES = {'.claude/scripts/beyin_v3_search.py', '.claude/scripts/beyin_v3_rehber.py',
               '.claude/scripts/beyin_v3_files.py', '.claude/scripts/beyin_v3_hook_main.py',
               '.claude/scripts/beyin_v3_patterns.py', '.claude/scripts/beyin_v3_http.py',
               '.claude/scripts/beyin_v3_human.py',
               '.claude/scripts/beyin_v3_yedek.py', '.claude/scripts/beyin_v3_yedek_pack.py',
               '.claude/scripts/beyin_v3_yedek_files.py', '.claude/scripts/beyin_v3_yedek_git.py',
               *(f'{home}/skills/beyin-neler/SKILL.md' for home in ('.agents', '.claude', '.kiro'))}
GONE_MODULES = {'.claude/scripts/beyin_v3_codex_sources.py'}  # #1255


KIRO, ROUTER = '.kiro/hooks/beyin-v3.json', 'AGENTS.md'
GUARD = re.compile(r"^if \(-not \[IO\.File\]::Exists\('.*?'\)\) \{ exit 0 \}; ")


def without_later_changes(name, raw):
    if name in (CLAUDE, KIRO):
        def encoded(match):
            script = GUARD.sub('', base64.b64decode(match[2]).decode('utf-16le'), count=1)
            return match[1] + base64.b64encode(script.encode('utf-16le'))
        raw = re.sub(rb'"test -f [^"]*? && exec ([^"]*) ; exit 0"', rb'"\1"', raw)
        return re.sub(rb'( -EncodedCommand )([\w+/=]+)', encoded, raw)
    if name == ROUTER:
        return re.sub(rb'(?s)<!-- beyin-v3:start -->.*?<!-- beyin-v3:end -->', b'BLOCK', raw)
    return raw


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
        root = Path(cls.enterClassContext(ScratchDirectory())).resolve()
        cls.old = previous_release(root / 'previous')

    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        self.env = isolated_env(self.base / 'home')

    def seed(self):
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
        done = run_here(root / 'scripts/install_v3.py',
                        ['--vault', self.vault, '--state', self.state, '--version', '3.0.0', *args], root, self.env)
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
                    self.assertEqual(without_later_changes(name, new[stage][name]),
                                     without_later_changes(name, old[stage][name]), name)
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
        return [[h.get('timeout') for h in group['hooks'] if RUNNER in command_text(h['command'])]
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

    def test_update_preview_of_a_default_vault_reads_as_before(self):
        on = {'hooks/claude': {'state': 'on', 'files': {CLAUDE: 'register', SHARED: 'skip'}},
              'hooks/codex': {'state': 'on', 'files': {CODEX: 'register', CONFIG: 'enable'}}}
        preview = {'status': 'plan', 'current_version': '3.0.0', 'version': '3.0.1',
                   'files': {'.claude/scripts/beyin_v3.py': 'updated', CLAUDE: 'unchanged'},
                   'trust_review_files': [], 'trust_review_required': False}
        old = runpy.run_path(str(self.old / 'scripts/beyin_entry.py'))['human_result'](preview, 'update')
        new = runpy.run_path(str(ROOT / 'scripts/beyin_entry.py'))['human_result']
        self.assertEqual(new(dict(preview, hook_ownership=on), 'update'), old)
        replaced = dict(on, **{'hooks/codex': {'state': 'replaced', 'files': {CODEX: 'skip', CONFIG: 'skip'},
                                               'registered': {CODEX: ['Stop']}}})
        text = new(dict(preview, hook_ownership=replaced), 'update')
        self.assertNotIn('hooks/claude', text)
        self.assertIn('hooks/codex (replaced) ' + CODEX, text)
        self.assertIn('Beyin kaydı hala çalışıyor (Stop)', text)


if __name__ == '__main__':
    unittest.main()
