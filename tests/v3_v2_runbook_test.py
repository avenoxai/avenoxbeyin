"""The V2 installers: the bash blocks of the runbooks and scripts/install.ps1.

SETUP.md PHASE 5 and docs/beyin-v2.md PHASE 7 write two Swift helpers and a PNG, then run the helpers with
`swift`. Another local account can create names in a shared temp folder first, so the block has to use a private
`mktemp -d` folder and skip the icon when any step fails. The tests run the real block with the system tools
stubbed (`uname`, `osacompile`, `swift`, `lsregister`).

install.ps1 installs the V2 runtime (no beyin.py) from the shared template/, which also carries the V3 engine and
skills. Sync-BeyinV2VaultLayout must leave no V3-only script, skill or protocol line behind, and the protocol it
writes must name the card heading that the frozen V2 session-start hooks read (#1652).
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import ROOT, inherited_env

LSREGISTER = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)
MARKER = 'ATTACKER_PAYLOAD'
BASH = shutil.which('bash')
AS_ROOT = hasattr(os, 'geteuid') and os.geteuid() == 0


def bash_block(name, heading):
    text = (ROOT / name).read_text(encoding='utf-8')
    match = re.search(re.escape(heading) + r'.*?```bash\n(.*?)\n```', text, re.S)
    if match is None:
        raise AssertionError(f'bash block after {heading!r} not found')
    return match.group(1)


def launcher_blocks():
    return {name: bash_block(name, heading) for name, heading in (
        ('SETUP.md', '## PHASE 5: Desktop launcher'), ('docs/beyin-v2.md', '## PHASE 7: Desktop launcher'))}


class SharedTempPathTest(unittest.TestCase):
    def test_no_block_uses_a_fixed_shared_temp_path(self):
        clone = bash_block('docs/beyin-v2.md', '## FAST PATH: clone the open-source template')
        self.assertIn('git clone https://github.com/avenoxai/avenoxbeyin.git', clone)
        for name, block in (*launcher_blocks().items(), ('fast path', clone)):
            with self.subTest(block=name):
                self.assertNotRegex(block, r'(?<![\w}])/tmp/')
                self.assertIn('mktemp -d', block)


SWIFT_STUB = r'''#!{python}
import json, os, stat, sys
script = sys.argv[1]
args = sys.argv[2:]
record = {{"script": script, "args": args}}
try:
    with open(script, encoding="utf-8", errors="replace") as handle:
        body = handle.read()
except OSError as exc:
    body = ""
    record["read_error"] = str(exc)
record["attacker"] = {marker!r} in body
record["appkit"] = "import AppKit" in body
parent = os.path.dirname(os.path.abspath(script))
try:
    record["parent_mode"] = stat.S_IMODE(os.lstat(parent).st_mode)
except OSError:
    record["parent_mode"] = None
with open({log!r}, "a", encoding="utf-8") as handle:
    handle.write(json.dumps(record) + "\n")
if script.endswith("render_brain.swift") and args:
    with open(args[0], "wb") as handle:
        handle.write(b"PNG")
'''


@unittest.skipIf(os.name == 'nt' or BASH is None, 'the launcher block is a POSIX shell block')
class LauncherBlockBehaviorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='beyin-launcher-'))
        self.home, self.shared, self.bindir = self.tmp / 'home', self.tmp / 'sharedtmp', self.tmp / 'bin'
        for folder in (self.home / 'Desktop', self.shared, self.bindir):
            folder.mkdir(parents=True)
        self.log = self.tmp / 'swift.log'
        for name, body in (
                ('uname', '#!/bin/sh\necho Darwin\n'), ('lsregister', '#!/bin/sh\nexit 0\n'),
                ('osacompile', '#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = "-o" ] && mkdir -p "$2"; shift; done\n'),
                ('swift', SWIFT_STUB.format(python=sys.executable, marker=MARKER, log=str(self.log)))):
            path = self.bindir / name
            path.write_text(body, encoding='utf-8')
            path.chmod(0o755)

    def tearDown(self):
        self.shared.chmod(0o755)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_block(self, block, tmpdir):
        # A block that names /tmp gets the fake shared folder, so the test never touches the real one.
        script = block.replace('{{OS_NAME}}', 'TestOS').replace('/tmp/', f'{self.shared}/')
        script = script.replace(LSREGISTER, str(self.bindir / 'lsregister'))
        env = inherited_env(HOME=str(self.home), TMPDIR=f'{tmpdir}/',
                            PATH=os.pathsep.join([str(self.bindir), '/usr/bin', '/bin']))
        return subprocess.run([BASH, '-c', script], env=env, capture_output=True, text=True, timeout=120)

    def swift_calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()]

    def empty_shared(self):
        self.log.unlink(missing_ok=True)
        self.shared.chmod(0o755)
        for path in self.shared.iterdir():
            path.unlink()

    @unittest.skipIf(AS_ROOT, 'root ignores the read-only bits that stand in for another owner')
    def test_planted_temp_files_are_never_run(self):
        for name, block in launcher_blocks().items():
            with self.subTest(block=name):
                self.empty_shared()
                # The other local account made every fixed name the block could use.
                for planted in ('render_brain.swift', 'set_icon.swift', 'brain.png'):
                    path = self.shared / planted
                    path.write_text(f'// {MARKER}\n', encoding='utf-8')
                    path.chmod(0o444)
                result = self.run_block(block, self.shared)
                calls = self.swift_calls()
                self.assertEqual([call for call in calls if call['attacker']], [], result.stderr)
                self.assertEqual(len(calls), 2, result.stderr)
                for call in calls:
                    self.assertTrue(call['appkit'], call)
                    self.assertEqual(call['parent_mode'], 0o700, call)
                    for path in (call['script'], *call['args']):
                        self.assertNotEqual(Path(path).parent, self.shared, call)
                # The private folder is cleaned up afterwards.
                self.assertFalse(Path(calls[0]['script']).parent.exists())
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_planted_symlink_never_clobbers_a_victim_file(self):
        victim = self.home / '.zshrc'
        for name, block in launcher_blocks().items():
            with self.subTest(block=name):
                self.empty_shared()
                victim.write_text('export IMPORTANT=1\n', encoding='utf-8')
                for script in ('render_brain.swift', 'set_icon.swift'):
                    (self.shared / script).symlink_to(victim)
                self.run_block(block, self.shared)
                self.assertEqual(victim.read_text(encoding='utf-8'), 'export IMPORTANT=1\n')

    @unittest.skipIf(AS_ROOT, 'root can write into a read-only folder')
    def test_temp_folder_failure_skips_the_icon_and_keeps_the_launcher(self):
        for name, block in launcher_blocks().items():
            with self.subTest(block=name):
                self.empty_shared()
                self.shared.chmod(0o555)
                result = self.run_block(block, self.tmp / 'no-such-tmp')
                self.assertEqual(self.swift_calls(), [], result.stderr)
                app = self.home / 'Desktop/TestOS.app'
                self.assertTrue(app.is_dir())
                app.rmdir()
                if name == 'SETUP.md':
                    self.assertIn('BASLATICI: macOS .app', result.stdout)


@unittest.skipIf(os.name == 'nt' or BASH is None, 'POSIX runbook')
class PlaceVaultBlockTest(unittest.TestCase):
    def test_phase_2_links_one_skill_store_without_a_broken_link(self):
        with tempfile.TemporaryDirectory(prefix='v2-place-vault-') as tmp:
            vault = Path(tmp).resolve() / 'Örnek Beyin'
            block = bash_block('SETUP.md', '## PHASE 2: Place the vault').replace('{{VAULT_PATH}}', str(vault))

            def run(*flags):
                return subprocess.run([BASH, *flags, '-c', block], cwd=ROOT, capture_output=True, text=True,
                                      env=inherited_env(HOME=tmp, PYTHONDONTWRITEBYTECODE='1'),
                                      encoding='utf-8', timeout=60)
            result = run('-e')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([str(path) for path in vault.rglob('*') if path.is_symlink() and not path.exists()], [])
            self.assertTrue((vault / '.agents/skills').is_symlink())
            self.assertTrue((vault / '.agents/skills/beyin-doktor/SKILL.md').is_file())
            run()  # an agent that runs the block again must not empty the skill store through the link
            self.assertTrue((vault / '.claude/skills/beyin-doktor/SKILL.md').is_file())
            self.assertTrue((vault / '.claude/skills/gecmis-import/SKILL.md').is_file())


INSTALL_PS1 = ROOT / 'scripts/install.ps1'
V2_CARD_HEADING = '## Session: YYYY-MM-DD: <etiket>'
V3_ONLY = ('note-read', 'note-edit', 'daily/v3/', 'knowledge/v3/outcomes.md', '<session_id[:8]>')
PLACEHOLDERS = {'{{OS_NAME}}': 'AylinOS', '{{USER_NAME}}': 'Aylin', '{{USER_BIO}}': 'Urun tasarimcisi',
                '{{COMPANION}}': 'Echo', '{{TODAY}}': '2026-12-19'}
POWERSHELL = shutil.which('pwsh') or shutil.which('powershell')


def filled_in(text):
    for key, value in PLACEHOLDERS.items():
        text = text.replace(key, value)
    return text


class InstallPs1V2LayoutTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v2-install-layout-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.vault = self.base / 'AylinOS'

    def sync_layout(self):
        runner = self.base / 'run.ps1'
        # Paths go in as arguments: an apostrophe in a temp path must not break the script.
        script = ('param([string]$installer, [string]$target)\n. $installer -PreflightOnly\n'
                  'Sync-BeyinV2VaultLayout -VaultPath $target\n')
        # UTF-8 with BOM so Windows PowerShell 5.1 reads the runner cleanly too.
        runner.write_bytes(b'\xef\xbb\xbf' + script.encode('utf-8'))
        result = subprocess.run([POWERSHELL, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(runner),
                                 str(INSTALL_PS1), str(self.vault)],
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.name == 'nt' and POWERSHELL, 'scripts/install.ps1 runs on Windows only')
    def test_v2_layout_strips_v3_only_files_and_adapts_router(self):
        vault = self.vault
        shutil.copytree(ROOT / 'template', vault)
        shutil.copy2(ROOT / 'scripts/skill.beyin-doktor.windows.md', vault / '.claude/skills/beyin-doktor/SKILL.md')
        for path in vault.rglob('*'):
            if path.is_file() and path.suffix in ('.md', '.json'):
                text = path.read_text(encoding='utf-8')
                if '{{' in text:
                    path.write_text(filled_in(text), encoding='utf-8', newline='\n')
        self.sync_layout()

        agent_skills = sorted(p.name for p in (vault / '.agents/skills').iterdir() if p.is_dir())
        self.assertEqual(agent_skills, ['beyin-doktor', 'gecmis-import'])
        self.assertIn('Get-BeyinPython', (vault / '.agents/skills/beyin-doktor/SKILL.md').read_text(encoding='utf-8'))
        self.assertEqual(sorted(p.name for p in (vault / '.claude/scripts').glob('beyin_v3*.py')), [])
        for runner in ('flush.py', 'compile.py', 'render_codex_hooks.py', 'render_antigravity_hooks.py'):
            self.assertTrue((vault / '.claude/scripts' / runner).is_file(), runner)

        claude_md = (vault / 'CLAUDE.md').read_text(encoding='utf-8')
        self.assertEqual(claude_md, (vault / 'AGENTS.md').read_text(encoding='utf-8'))
        for needed in ('daily/YYYY-MM-DD.md', 'flush.py', 'compile.py', V2_CARD_HEADING, '## Previous Sessions'):
            self.assertIn(needed, claude_md)
        for missing in V3_ONLY + ('## YYYY-MM-DD HH:MM',):
            self.assertNotIn(missing, claude_md)
        self.assertNotRegex(claude_md, r'\{\{[A-Z_]+\}\}')

    @unittest.skipUnless(os.name == 'nt' and POWERSHELL, 'scripts/install.ps1 runs on Windows only')
    def test_v2_layout_keeps_crlf_router_line_endings(self):
        shutil.copytree(ROOT / 'template', self.vault)
        router = self.vault / 'CLAUDE.md'
        text = filled_in(router.read_text(encoding='utf-8'))
        router.write_bytes(text.replace('\r\n', '\n').replace('\n', '\r\n').encode('utf-8'))
        self.sync_layout()

        written = router.read_bytes()
        self.assertEqual(written, (self.vault / 'AGENTS.md').read_bytes())
        self.assertIn(b'\r\n', written)
        self.assertNotIn(b'\n', written.replace(b'\r\n', b''))
        self.assertIn(V2_CARD_HEADING, written.decode('utf-8'))
        for missing in V3_ONLY:
            self.assertNotIn(missing, written.decode('utf-8'))

    def test_install_ps1_stays_windows_powershell_51_loadable(self):
        source = INSTALL_PS1.read_text(encoding='utf-8')
        self.assertFalse(INSTALL_PS1.read_bytes().startswith(b'\xef\xbb\xbf'))
        self.assertNotRegex(source, r'(?im)^\s*#requires\s+-Version\s+7')
        sync = source[source.index('function Sync-BeyinV2VaultLayout'):source.index('if ($PreflightOnly) { return }')]
        # Loaded by Windows PowerShell 5.1 through -PreflightOnly: keep its bytes ASCII.
        self.assertTrue(sync.isascii())

    def test_frozen_v2_session_start_reads_the_card_heading_install_ps1_writes(self):
        # The Turkish text in install.ps1 is \u-escaped ASCII; decode it the way Regex.Unescape does.
        protocol = re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m[1], 16)), INSTALL_PS1.read_text(encoding='utf-8'))
        self.assertIn('`' + V2_CARD_HEADING + '`', protocol)
        self.assertNotIn('`## YYYY-MM-DD HH:MM', protocol)
        self.assertIn("'^## Session:'", (ROOT / 'template/.claude/hooks/session-start.ps1').read_text(encoding='utf-8'))
        seed = (ROOT / 'template/🔮 850-Companion/Last-Session.md').read_text(encoding='utf-8')
        self.assertTrue(seed.startswith('# Last Session\n\n## Session: {{TODAY}}: '))
        if os.name == 'nt' or not BASH:
            self.skipTest('POSIX bash needed to run session-start.sh')
        hooks, memory = self.vault / '.claude/hooks', self.vault / '🔮 850-Companion'
        for folder in (hooks, self.vault / '.claude/scripts/.state', memory):
            folder.mkdir(parents=True)
        for name in ('lib.sh', 'session-start.sh'):
            shutil.copy2(ROOT / 'template/.claude/hooks' / name, hooks / name)
        card = V2_CARD_HEADING.replace('YYYY-MM-DD', '2026-12-19').replace('<etiket>', 'kurulum-sonrasi')
        (memory / 'Last-Session.md').write_text(
            '# Last Session\n\n' + card + '\nV2_PROTOCOL_CARD_BODY\n\n'
            '## Session: 2026-12-18: Genesis\nGENESIS_BODY\n\n'
            '## Previous Sessions\nPREVIOUS_SECRET\n', encoding='utf-8', newline='\n')
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.vault))
        env.pop('BEYIN_INVOKED_BY', None)
        result = subprocess.run([BASH, str(hooks / 'session-start.sh')],
                                input='{"session_id":"t-1652","transcript_path":"/tmp/t.jsonl"}\n',
                                capture_output=True, text=True, encoding='utf-8', env=env, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        context = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
        for wanted in ('[Hafıza: Son Oturum]', 'V2_PROTOCOL_CARD_BODY', 'GENESIS_BODY'):
            self.assertIn(wanted, context)
        self.assertNotIn('PREVIOUS_SECRET', context)


if __name__ == '__main__':
    unittest.main()
