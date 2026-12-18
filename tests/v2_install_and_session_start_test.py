"""Regression tests for V2/V3 template consistency, session-start.{sh,ps1}, and scripts/install.ps1.

Verifies:
1. template/.claude/hooks/session-start.sh and session-start.ps1 extract both V2 (`## Session:`)
   and V3 (`## YYYY-MM-DD HH:MM ...`) Last-Session.md cards and stop at `## Previous` / `## Önceki`.
2. scripts/install.ps1's V2 vault layout helper (`Sync-BeyinV2VaultLayout`) loads under Windows
   PowerShell 5.1, strips V3-only skills (`beyin`, `beyin-guncelle`, `beyin-kontrol`, `veri-cek`)
   and V3-only `beyin_v3*.py` scripts from the V2 vault, mirrors `.claude/skills` to
   `.agents/skills`, and adapts installed `CLAUDE.md`/`AGENTS.md` to the installed V2 runtime.
3. template/ files (`CLAUDE.md`, `Last-Session.md`, `knowledge/index.md`, `knowledge/log.md`)
   carry no V2/V3 contradictions.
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

from v3_package_helpers import ROOT

SESSION_START_SH = ROOT / 'template/.claude/hooks/session-start.sh'
SESSION_START_PS1 = ROOT / 'template/.claude/hooks/session-start.ps1'
INSTALL_PS1 = ROOT / 'scripts/install.ps1'


def _find_bash():
    git = shutil.which('git')
    if git:
        candidate = Path(git).resolve().parent.parent / 'usr/bin/bash.exe'
        if candidate.is_file():
            return str(candidate)
    if os.name != 'nt':
        found = shutil.which('bash')
        if found:
            return found
    return None


def _find_powershell():
    for exe in ('pwsh', 'powershell'):
        found = shutil.which(exe)
        if found:
            return found
    return None


class V2InstallAndSessionStartTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v2-install-session-start-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def _run_session_start_sh(self, last_session_text):
        bash = _find_bash()
        if not bash:
            self.skipTest('bash not available on this host')
        vault = self.base / ('vault-sh-' + str(abs(hash(last_session_text)) % 100000))
        hooks = vault / '.claude/hooks'
        state = vault / '.claude/scripts/.state'
        memory = vault / '🔮 850-Companion'
        hooks.mkdir(parents=True)
        state.mkdir(parents=True)
        memory.mkdir(parents=True)
        for name in ('lib.sh', 'session-start.sh'):
            shutil.copy2(ROOT / 'template/.claude/hooks' / name, hooks / name)
        (memory / 'Last-Session.md').write_text(last_session_text, encoding='utf-8', newline='\n')
        env = dict(os.environ, CLAUDE_PROJECT_DIR=vault.as_posix())
        env.pop('BEYIN_INVOKED_BY', None)
        # Ensure Git usr/bin tools (awk, sed, tr, grep) and a real python3 shim are on PATH.
        bash_dir = str(Path(bash).parent)
        shim_dir = self.base / 'bin-sh'
        shim_dir.mkdir(exist_ok=True)
        py_exe = Path(sys.executable).as_posix()
        (shim_dir / 'python3').write_text(f'#!/bin/sh\nexec "{py_exe}" "$@"\n', encoding='utf-8', newline='\n')
        env['PATH'] = str(shim_dir) + os.pathsep + bash_dir + os.pathsep + env.get('PATH', '')
        script_arg = (hooks / 'session-start.sh').as_posix()
        result = subprocess.run(
            [bash, script_arg],
            input='{"session_id":"test-sess-01","transcript_path":"/tmp/t.jsonl"}\n',
            capture_output=True,
            text=True,
            encoding='utf-8',
            env=env,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        return payload['hookSpecificOutput']['additionalContext']

    def _run_session_start_ps1_extract(self, last_session_text):
        ps = _find_powershell()
        if not ps:
            self.skipTest('PowerShell not available on this host')
        ps1_text = SESSION_START_PS1.read_text(encoding='utf-8')
        match = re.search(
            r'(\$lastSession = \'\'\r?\n\$lastSessionPath = .*?\$lastSession = \(\$kept \| Select-Object -First 50\) -join "`n"\r?\n\})',
            ps1_text,
            re.S,
        )
        self.assertIsNotNone(match, 'Could not locate Last-Session extraction block in session-start.ps1')
        block = match.group(1)

        vault = self.base / ('vault-ps-' + str(abs(hash(last_session_text)) % 100000))
        memory = vault / '🔮 850-Companion'
        memory.mkdir(parents=True)
        (memory / 'Last-Session.md').write_text(last_session_text, encoding='utf-8', newline='\n')

        harness = (
            "Set-StrictMode -Version Latest\n"
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
            f"$script:BeyinMemoryDir = '{str(memory)}'\n"
            "function Get-BeyinFileLines { param([string]$Path) "
            "if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return @() } "
            "return @([System.IO.File]::ReadAllLines($Path, [System.Text.UTF8Encoding]::new($false))) }\n"
            + block
            + "\nWrite-Output $lastSession\n"
        )
        runner = self.base / 'run-ps1-extract.ps1'
        # Write UTF-8 with BOM so Windows PowerShell 5.1 decodes Turkish characters cleanly too.
        runner.write_bytes(b'\xef\xbb\xbf' + harness.encode('utf-8'))
        result = subprocess.run(
            [ps, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(runner)],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_session_start_sh_reads_both_v2_and_v3_last_session_headings(self):
        v2_doc = (
            '# Last Session\n\n'
            '## Session: 2026-12-18: V2 Oturum\n'
            'V2_CARD_BODY_LINE\n\n'
            '## Previous Sessions\n'
            'V2_PREVIOUS_SECRET\n'
        )
        ctx_v2 = self._run_session_start_sh(v2_doc)
        self.assertIn('[Hafıza: Son Oturum]', ctx_v2)
        self.assertIn('V2_CARD_BODY_LINE', ctx_v2)
        self.assertNotIn('V2_PREVIOUS_SECRET', ctx_v2)

        v3_doc = (
            '# Last Session\n\n'
            '## 2026-12-18 14:30 · release-kontrol · a1b2c3d4\n'
            'V3_CARD_BODY_LINE\n\n'
            '## Önceki Oturumlar\n'
            'V3_PREVIOUS_SECRET\n'
        )
        ctx_v3 = self._run_session_start_sh(v3_doc)
        self.assertIn('[Hafıza: Son Oturum]', ctx_v3)
        self.assertIn('V3_CARD_BODY_LINE', ctx_v3)
        self.assertNotIn('V3_PREVIOUS_SECRET', ctx_v3)

    def test_session_start_ps1_reads_both_v2_and_v3_last_session_headings(self):
        v2_doc = (
            '# Last Session\n\n'
            '## Session: 2026-12-18: V2 Oturum\n'
            'V2_CARD_BODY_LINE\n\n'
            '## Previous Sessions\n'
            'V2_PREVIOUS_SECRET\n'
        )
        out_v2 = self._run_session_start_ps1_extract(v2_doc)
        self.assertIn('V2_CARD_BODY_LINE', out_v2)
        self.assertNotIn('V2_PREVIOUS_SECRET', out_v2)

        v3_doc = (
            '# Last Session\n\n'
            '## 2026-12-18 14:30 · release-kontrol · a1b2c3d4\n'
            'V3_CARD_BODY_LINE\n\n'
            '## Önceki Oturumlar\n'
            'V3_PREVIOUS_SECRET\n'
        )
        out_v3 = self._run_session_start_ps1_extract(v3_doc)
        self.assertIn('V3_CARD_BODY_LINE', out_v3)
        self.assertNotIn('V3_PREVIOUS_SECRET', out_v3)

    def test_install_ps1_v2_layout_strips_v3_only_files_and_adapts_router(self):
        ps = _find_powershell()
        if not ps:
            self.skipTest('PowerShell not available on this host')
        # Ensure install.ps1 stays Windows PowerShell 5.1 compatible (Test-Preflight.ps1 contract).
        src = INSTALL_PS1.read_text(encoding='utf-8')
        self.assertNotRegex(src, r'(?im)^\s*#requires\s+-Version\s+7')

        vault = self.base / 'AylinOS'
        shutil.copytree(ROOT / 'template', vault)
        shutil.copy2(ROOT / 'scripts/skill.beyin-doktor.windows.md',
                     vault / '.claude/skills/beyin-doktor/SKILL.md')

        # Simulate placeholder resolution cleanly in UTF-8 without requiring PS7 utf8NoBOM.
        replacements = {
            '{{OS_NAME}}': 'AylinOS',
            '{{USER_NAME}}': 'Aylin',
            '{{USER_BIO}}': 'Urun tasarimcisi',
            '{{COMPANION}}': 'Echo',
            '{{VAULT_PATH}}': str(vault),
            '{{TODAY}}': '2026-12-18',
        }
        for path in vault.rglob('*'):
            if path.is_file() and path.suffix in ('.md', '.json'):
                text = path.read_text(encoding='utf-8')
                if '{{' in text:
                    for key, val in replacements.items():
                        text = text.replace(key, val)
                    path.write_text(text, encoding='utf-8', newline='\n')

        script = (
            f". '{str(INSTALL_PS1)}' -PreflightOnly\n"
            f"Sync-BeyinV2VaultLayout -VaultPath '{str(vault)}'\n"
        )
        runner = self.base / 'run-v2-layout.ps1'
        runner.write_bytes(b'\xef\xbb\xbf' + script.encode('utf-8'))
        result = subprocess.run(
            [ps, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(runner)],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        # V3-only skills must not survive in .agents/skills without beyin.py.
        agent_skills = sorted(p.name for p in (vault / '.agents/skills').iterdir() if p.is_dir())
        self.assertEqual(agent_skills, ['beyin-doktor', 'gecmis-import'])
        self.assertIn('Get-BeyinPython', (vault / '.agents/skills/beyin-doktor/SKILL.md').read_text(encoding='utf-8'))

        # V3-only engine scripts must not be left stranded in a V2 vault.
        leftover_v3_scripts = sorted(p.name for p in (vault / '.claude/scripts').glob('beyin_v3*.py'))
        self.assertEqual(leftover_v3_scripts, [])
        self.assertTrue((vault / '.claude/scripts/flush.py').is_file())
        self.assertTrue((vault / '.claude/scripts/compile.py').is_file())

        # Installed CLAUDE.md and AGENTS.md must match and avoid missing V3-only commands.
        claude_md = (vault / 'CLAUDE.md').read_text(encoding='utf-8')
        agents_md = (vault / 'AGENTS.md').read_text(encoding='utf-8')
        self.assertEqual(claude_md, agents_md)
        self.assertIn('daily/YYYY-MM-DD.md', claude_md)
        self.assertIn('flush.py', claude_md)
        self.assertIn('compile.py', claude_md)
        for missing_v3 in ('note-read', 'note-edit', 'daily/v3/', 'knowledge/v3/outcomes.md'):
            self.assertNotIn(missing_v3, claude_md)
        self.assertNotRegex(claude_md, r'\{\{[A-Z_]+\}\}')

    def test_install_ps1_v2_layout_handles_crlf_claude_md_and_ps1_files_have_no_bom(self):
        ps = _find_powershell()
        if not ps:
            self.skipTest('PowerShell not available on this host')
        for ps1_path in (INSTALL_PS1, SESSION_START_PS1):
            self.assertFalse(ps1_path.read_bytes().startswith(b'\xef\xbb\xbf'), str(ps1_path))

        vault = self.base / 'CrlfVault'
        shutil.copytree(ROOT / 'template', vault)
        claude_path = vault / 'CLAUDE.md'
        # Simulate Windows Set-Content / core.autocrlf=true writing CRLF line endings.
        crlf_text = (
            claude_path.read_text(encoding='utf-8')
            .replace('{{OS_NAME}}', 'CrlfOS')
            .replace('{{USER_NAME}}', 'Deniz')
            .replace('{{USER_BIO}}', 'Gelistirici')
            .replace('{{COMPANION}}', 'Atlas')
            .replace('\r\n', '\n')
            .replace('\n', '\r\n')
        )
        claude_path.write_bytes(crlf_text.encode('utf-8'))

        script = (
            f". '{str(INSTALL_PS1)}' -PreflightOnly\n"
            f"Sync-BeyinV2VaultLayout -VaultPath '{str(vault)}'\n"
        )
        runner = self.base / 'run-v2-layout-crlf.ps1'
        runner.write_bytes(b'\xef\xbb\xbf' + script.encode('utf-8'))
        result = subprocess.run(
            [ps, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(runner)],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        claude_bytes = claude_path.read_bytes()
        agents_bytes = (vault / 'AGENTS.md').read_bytes()
        self.assertEqual(claude_bytes, agents_bytes)
        self.assertIn(b'\r\n', claude_bytes)
        claude_text = claude_bytes.decode('utf-8')
        self.assertIn('daily/YYYY-MM-DD.md', claude_text)
        self.assertIn('flush.py', claude_text)
        self.assertIn('compile.py', claude_text)
        for missing_v3 in ('note-read', 'note-edit', 'daily/v3/', 'knowledge/v3/outcomes.md'):
            self.assertNotIn(missing_v3, claude_text)

    def test_template_markdown_references_are_consistent_across_v2_and_v3(self):
        claude_tpl = (ROOT / 'template/CLAUDE.md').read_text(encoding='utf-8')
        self.assertIn('daily/v3/', claude_tpl)
        self.assertIn('daily/YYYY-MM-DD.md', claude_tpl)

        last_tpl = (ROOT / 'template/🔮 850-Companion/Last-Session.md').read_text(encoding='utf-8')
        self.assertIn('## {{TODAY}} 00:00 ·', last_tpl)

        index_tpl = (ROOT / 'template/knowledge/index.md').read_text(encoding='utf-8')
        self.assertIn('V3', index_tpl)
        self.assertIn('V2', index_tpl)

        log_tpl = (ROOT / 'template/knowledge/log.md').read_text(encoding='utf-8')
        self.assertIn('V3', log_tpl)
        self.assertIn('V2', log_tpl)


if __name__ == '__main__':
    unittest.main()
