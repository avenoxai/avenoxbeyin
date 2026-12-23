"""scripts/install.ps1 V2 vault layout and the V2/V3 template texts (#1652).

install.ps1 installs the legacy V2 runtime (no beyin.py) from the shared template/, which also
carries the V3 engine and skills. Sync-BeyinV2VaultLayout must leave no V3-only script, skill or
protocol line behind, and the protocol it writes must name the card heading that the
fingerprint-frozen V2 session-start hooks actually read ('## Session:'), never the V3 card heading.

The V2 hooks themselves stay byte-identical (RELEASED_V2_HOOKS in v3_install_legacy_test.py).
Based on the tests in #1653 by @bakiabaci.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from v3_package_helpers import ROOT

INSTALL_PS1 = ROOT / 'scripts/install.ps1'
SESSION_START_SH = ROOT / 'template/.claude/hooks/session-start.sh'
SESSION_START_PS1 = ROOT / 'template/.claude/hooks/session-start.ps1'
LAST_SESSION_SEED = ROOT / 'template/🔮 850-Companion/Last-Session.md'
V2_CARD_HEADING = '## Session: YYYY-MM-DD: <etiket>'
V3_ONLY = ('note-read', 'note-edit', 'daily/v3/', 'knowledge/v3/outcomes.md', '<session_id[:8]>')
PLACEHOLDERS = {'{{OS_NAME}}': 'AylinOS', '{{USER_NAME}}': 'Aylin', '{{USER_BIO}}': 'Urun tasarimcisi',
                '{{COMPANION}}': 'Echo', '{{TODAY}}': '2026-12-19'}


def _powershell():
    for exe in ('pwsh', 'powershell'):
        found = shutil.which(exe)
        if found:
            return found
    return None


def _ps1_unescaped_literals(source):
    """The Turkish text in install.ps1 is \\u-escaped ASCII; decode it the way Regex.Unescape does."""
    text = re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m[1], 16)), source)
    return text.encode('utf-16', 'surrogatepass').decode('utf-16')


class InstallPs1V2LayoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v2-install-layout-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def _sync(self, vault):
        # install.ps1 is the native Windows installer; its own CI (windows.yml) is Windows only.
        if os.name != 'nt':
            self.skipTest('scripts/install.ps1 runs on Windows only')
        ps = _powershell()
        if not ps:
            self.skipTest('PowerShell not available on this host')
        runner = self.base / ('run-' + vault.name + '.ps1')
        # Paths go in as arguments: an apostrophe in a temp path must not break the script.
        script = "param([string]$installer, [string]$target)\n. $installer -PreflightOnly\nSync-BeyinV2VaultLayout -VaultPath $target\n"
        # UTF-8 with BOM so Windows PowerShell 5.1 reads the runner cleanly too.
        runner.write_bytes(b'\xef\xbb\xbf' + script.encode('utf-8'))
        result = subprocess.run([ps, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(runner),
                                 str(INSTALL_PS1), str(vault)],
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_v2_layout_strips_v3_only_files_and_adapts_router(self):
        vault = self.base / 'AylinOS'
        shutil.copytree(ROOT / 'template', vault)
        shutil.copy2(ROOT / 'scripts/skill.beyin-doktor.windows.md', vault / '.claude/skills/beyin-doktor/SKILL.md')
        for path in vault.rglob('*'):
            if path.is_file() and path.suffix in ('.md', '.json'):
                text = path.read_text(encoding='utf-8')
                if '{{' in text:
                    for key, value in PLACEHOLDERS.items():
                        text = text.replace(key, value)
                    path.write_text(text, encoding='utf-8', newline='\n')
        self._sync(vault)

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

    def test_v2_layout_keeps_crlf_router_line_endings(self):
        vault = self.base / 'CrlfVault'
        shutil.copytree(ROOT / 'template', vault)
        claude_path = vault / 'CLAUDE.md'
        text = claude_path.read_text(encoding='utf-8')
        for key, value in PLACEHOLDERS.items():
            text = text.replace(key, value)
        claude_path.write_bytes(text.replace('\r\n', '\n').replace('\n', '\r\n').encode('utf-8'))
        self._sync(vault)

        claude_bytes = claude_path.read_bytes()
        self.assertEqual(claude_bytes, (vault / 'AGENTS.md').read_bytes())
        self.assertIn(b'\r\n', claude_bytes)
        self.assertNotIn(b'\n', claude_bytes.replace(b'\r\n', b''))
        claude_text = claude_bytes.decode('utf-8')
        self.assertIn(V2_CARD_HEADING, claude_text)
        for missing in V3_ONLY:
            self.assertNotIn(missing, claude_text)

    def test_install_ps1_stays_windows_powershell_51_loadable(self):
        source = INSTALL_PS1.read_text(encoding='utf-8')
        self.assertFalse(INSTALL_PS1.read_bytes().startswith(b'\xef\xbb\xbf'))
        self.assertNotRegex(source, r'(?im)^\s*#requires\s+-Version\s+7')
        sync = source[source.index('function Sync-BeyinV2VaultLayout'):source.index('if ($PreflightOnly) { return }')]
        # Loaded by Windows PowerShell 5.1 through -PreflightOnly: keep its bytes ASCII.
        self.assertTrue(sync.isascii())

    def test_frozen_v2_session_start_reads_the_card_heading_install_ps1_writes(self):
        # The protocol install.ps1 writes must name a heading the unchanged V2 hooks read.
        protocol = _ps1_unescaped_literals(INSTALL_PS1.read_text(encoding='utf-8'))
        self.assertIn('`' + V2_CARD_HEADING + '`', protocol)
        self.assertNotIn('`## YYYY-MM-DD HH:MM', protocol)
        self.assertIn("/^## Session:/ { active = 1 }", SESSION_START_SH.read_text(encoding='utf-8'))
        self.assertIn("'^## Session:'", SESSION_START_PS1.read_text(encoding='utf-8'))
        self.assertTrue(LAST_SESSION_SEED.read_text(encoding='utf-8').startswith(
            '# Last Session\n\n## Session: {{TODAY}}: '))

        bash = shutil.which('bash')
        if os.name == 'nt' or not bash:
            self.skipTest('POSIX bash needed to run session-start.sh')
        vault = self.base / 'vault-sh'
        hooks = vault / '.claude/hooks'
        memory = vault / '🔮 850-Companion'
        hooks.mkdir(parents=True)
        (vault / '.claude/scripts/.state').mkdir(parents=True)
        memory.mkdir(parents=True)
        for name in ('lib.sh', 'session-start.sh'):
            shutil.copy2(ROOT / 'template/.claude/hooks' / name, hooks / name)
        card = V2_CARD_HEADING.replace('YYYY-MM-DD', '2026-12-19').replace('<etiket>', 'kurulum-sonrasi')
        (memory / 'Last-Session.md').write_text(
            '# Last Session\n\n' + card + '\nV2_PROTOCOL_CARD_BODY\n\n'
            '## Session: 2026-12-18: Genesis\nGENESIS_BODY\n\n'
            '## Previous Sessions\nPREVIOUS_SECRET\n', encoding='utf-8', newline='\n')
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(vault))
        env.pop('BEYIN_INVOKED_BY', None)
        result = subprocess.run([bash, str(hooks / 'session-start.sh')],
                                input='{"session_id":"t-1652","transcript_path":"/tmp/t.jsonl"}\n',
                                capture_output=True, text=True, encoding='utf-8', env=env, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        context = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
        self.assertIn('[Hafıza: Son Oturum]', context)
        self.assertIn('V2_PROTOCOL_CARD_BODY', context)
        self.assertIn('GENESIS_BODY', context)
        self.assertNotIn('PREVIOUS_SECRET', context)

    def test_template_texts_name_both_v2_and_v3_layouts(self):
        router = (ROOT / 'template/CLAUDE.md').read_text(encoding='utf-8')
        row = next(line for line in router.splitlines() if line.startswith('| Geçmiş oturum kaydı |'))
        self.assertIn('`daily/v3/`', row)
        self.assertIn('`daily/YYYY-MM-DD.md`', row)
        for name in ('index.md', 'log.md'):
            text = (ROOT / 'template/knowledge' / name).read_text(encoding='utf-8')
            self.assertIn('V3', text)
            self.assertIn('V2', text)
            self.assertIn('compile.py', text)
        for text in (router, (ROOT / 'template/knowledge/index.md').read_text(encoding='utf-8'),
                     (ROOT / 'template/knowledge/log.md').read_text(encoding='utf-8')):
            for forbidden in ('\u2014', '\u2013', '\u00e2'):  # em dash, en dash, circumflex a
                self.assertNotIn(forbidden, text)


if __name__ == '__main__':
    unittest.main()
