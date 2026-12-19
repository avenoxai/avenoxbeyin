"""Regression tests for legacy V2 beyin-doktor checks (POSIX and Windows).

Covers:
- Check 8 reading multi-line JSON objects written by compile.write_health() and single-line JSON
  objects written by flush.write_health(), plus legacy JSONL fallback and corrupt JSON detection.
- Windows Check 4b recognizing `agy` when `claude` is absent.
- Check 5 reporting a non-empty timestamp for 0-byte `python3-missing` markers written by lib.sh/lib.ps1.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from v3_package_helpers import ROOT, inherited_env

POSIX_DOCTOR = ROOT / 'template/.claude/skills/beyin-doktor/SKILL.md'
WINDOWS_DOCTOR = ROOT / 'scripts/skill.beyin-doktor.windows.md'


def _load_module(name, path):
    parent = str(path.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _section_code_block(markdown_path, heading_prefix, fence_lang):
    text = markdown_path.read_text(encoding='utf-8')
    marker = f'\n### {heading_prefix}'
    idx = text.find(marker)
    if idx < 0:
        raise AssertionError(f'Section {heading_prefix!r} not found in {markdown_path}')
    rest = text[idx + len(marker):]
    next_sec = rest.find('\n### ')
    section = rest if next_sec < 0 else rest[:next_sec]
    match = re.search(rf'```{re.escape(fence_lang)}\r?\n(.*?)\r?\n```', section, re.S)
    if not match:
        raise AssertionError(f'Code block ```{fence_lang} not found in section {heading_prefix!r} of {markdown_path}')
    return match.group(1)


def _extract_heredoc_python(bash_block):
    match = re.search(r"python3\s+-\s+<<'PYCHK'\r?\n(.*?)\r?\nPYCHK", bash_block, re.S)
    if not match:
        raise AssertionError('Expected python3 heredoc PYCHK in bash Check 8 block')
    return match.group(1)


def _powershell_exe():
    for exe in ('pwsh', 'powershell'):
        found = shutil.which(exe)
        if found:
            return found
    return None


class V2DoctorChecksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v2-doctor-checks-')
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.state = self.vault / '.claude/scripts/.state'
        self.state.mkdir(parents=True)
        self.compile_mod = _load_module('v2_doctor_compile', ROOT / 'template/.claude/scripts/compile.py')
        self.flush_mod = _load_module('v2_doctor_flush', ROOT / 'template/.claude/scripts/flush.py')

    def _run_posix_check8(self):
        bash_block = _section_code_block(POSIX_DOCTOR, '8.', 'bash')
        py_code = _extract_heredoc_python(bash_block)
        env = inherited_env(PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        result = subprocess.run(
            [sys.executable, '-B', '-c', py_code],
            cwd=str(self.vault),
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def _run_ps_block(self, script_text, env=None):
        ps = _powershell_exe()
        if not ps:
            self.skipTest('PowerShell not available on this host')
        script_file = Path(self.tmp.name) / 'check.ps1'
        script_file.write_text(script_text, encoding='utf-8')
        run_env = inherited_env()
        if env:
            run_env.update(env)
        result = subprocess.run(
            [ps, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script_file)],
            cwd=str(self.vault),
            env=run_env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_posix_check8_parses_compile_multiline_health_json(self):
        self.compile_mod.write_health(self.state, 'fail:timeout')
        out = self._run_posix_check8()
        self.assertIn('HATA | compile | fail:timeout |', out)
        self.assertIn('ozet: son 48 saatte 1 hata, 0 uyari', out)

    def test_posix_check8_parses_warning_flush_jsonl_and_corrupt(self):
        self.compile_mod.write_health(self.state, 'warn:summary-schema-retried', warning=True)
        out_warn = self._run_posix_check8()
        self.assertIn('UYARI | compile | warn:summary-schema-retried |', out_warn)
        self.assertIn('ozet: son 48 saatte 0 hata, 1 uyari', out_warn)

        self.flush_mod.write_health(self.state, 'claude-exit-1')
        out_flush = self._run_posix_check8()
        self.assertIn('HATA | flush | claude-exit-1 |', out_flush)
        self.assertIn('ozet: son 48 saatte 1 hata, 0 uyari', out_flush)

        now = int(time.time())
        jsonl = (
            json.dumps({'ts': now, 'component': 'flush', 'error': 'warn:summary-schema-retried'}) + '\n'
            + json.dumps({'ts': now, 'component': 'compile', 'error': 'fail:timeout'}) + '\n'
        )
        (self.state / 'health.json').write_text(jsonl, encoding='utf-8')
        out_jsonl = self._run_posix_check8()
        self.assertIn('ozet: son 48 saatte 1 hata, 1 uyari', out_jsonl)

        (self.state / 'health.json').write_text('{corrupt json\n', encoding='utf-8')
        out_corrupt = self._run_posix_check8()
        self.assertIn('HATA | health | okunamayan-json', out_corrupt)
        self.assertIn('ozet: son 48 saatte 1 hata, 0 uyari', out_corrupt)

    def test_posix_check8_skips_records_that_are_not_objects(self):
        # A bare string row (an array member or a JSONL line) used to crash on r.get().
        record = json.dumps({'ts': int(time.time()), 'component': 'flush', 'error': 'fail:x'})
        for raw in ('["warn:loose", ' + record + ']', '"warn:loose"\n' + record + '\n{broken\n'):
            with self.subTest(raw=raw):
                (self.state / 'health.json').write_text(raw, encoding='utf-8')
                out = self._run_posix_check8()
                self.assertIn('HATA | flush | fail:x |', out)
                self.assertIn('ozet: son 48 saatte 1 hata, 0 uyari', out)

    def test_windows_check8_parses_compile_multiline_health_json_and_fallbacks(self):
        ps_block = _section_code_block(WINDOWS_DOCTOR, '8.', 'powershell')

        self.compile_mod.write_health(self.state, 'fail:timeout')
        out = self._run_ps_block(ps_block)
        self.assertIn('HATA | compile | fail:timeout |', out)
        self.assertIn('ozet: son 48 saatte 1 hata, 0 uyari', out)

        self.flush_mod.write_health(self.state, 'warn:summary-schema-retried', warning=True)
        out_warn = self._run_ps_block(ps_block)
        self.assertIn('UYARI | flush | warn:summary-schema-retried |', out_warn)
        self.assertIn('ozet: son 48 saatte 0 hata, 1 uyari', out_warn)

        now = int(time.time())
        jsonl = (
            json.dumps({'ts': now, 'component': 'flush', 'error': 'warn:summary-schema-retried'}) + '\n'
            + json.dumps({'ts': now, 'component': 'compile', 'error': 'fail:timeout'}) + '\n'
        )
        (self.state / 'health.json').write_text(jsonl, encoding='utf-8')
        out_jsonl = self._run_ps_block(ps_block)
        self.assertIn('ozet: son 48 saatte 1 hata, 1 uyari', out_jsonl)

        (self.state / 'health.json').write_text('{corrupt json\n', encoding='utf-8')
        out_corrupt = self._run_ps_block(ps_block)
        self.assertIn('HATA | health | okunamayan-json', out_corrupt)
        self.assertIn('ozet: son 48 saatte 1 hata, 0 uyari', out_corrupt)

    def test_windows_check4b_handles_agy_and_missing_cli(self):
        ps_block = _section_code_block(WINDOWS_DOCTOR, '4b.', 'powershell')
        bin_dir = Path(self.tmp.name) / 'bin-agy'
        bin_dir.mkdir()
        # Get-Command resolves agy.cmd through PATHEXT only on Windows; PowerShell on
        # Linux and macOS (present on CI runners) needs an executable without extension.
        if os.name == 'nt':
            (bin_dir / 'agy.cmd').write_text('@echo off\r\necho agy-stub\r\n', encoding='ascii')
        else:
            stub = bin_dir / 'agy'
            stub.write_text('#!/bin/sh\necho agy-stub\n', encoding='ascii')
            stub.chmod(0o755)

        out_agy = self._run_ps_block(ps_block, env={'PATH': str(bin_dir)})
        self.assertIn("agy kullaniliyor, bu kontrol claude'a ozgu", out_agy)

        empty_dir = Path(self.tmp.name) / 'bin-empty'
        empty_dir.mkdir()
        out_none = self._run_ps_block(ps_block, env={'PATH': str(empty_dir)})
        self.assertIn('model CLI: YOK', out_none)

    def test_check5_reports_timestamp_for_zero_byte_python3_missing_marker(self):
        marker = self.state / 'python3-missing'
        marker.write_bytes(b'')

        ps_block = _section_code_block(WINDOWS_DOCTOR, '5.', 'powershell')
        out_win = self._run_ps_block(ps_block).strip()
        self.assertRegex(out_win, r'^isaret VAR, tarih: \d{4}-\d{2}-\d{2} \d{2}:\d{2}$')

    def test_posix_check5_reports_timestamp_for_zero_byte_python3_missing_marker(self):
        bash = shutil.which('bash')
        if os.name == 'nt' or not bash:
            self.skipTest('POSIX shell not available on this host')
        marker = self.state / 'python3-missing'
        bash_block = _section_code_block(POSIX_DOCTOR, '5.', 'bash')
        run = lambda: subprocess.run([bash, '-c', bash_block], cwd=str(self.vault), env=inherited_env(),
                                     capture_output=True, text=True, encoding='utf-8', timeout=30).stdout.strip()
        marker.write_bytes(b'')
        # GNU stat reads -f as --file-system and prints file-system rows: the date must be the mtime alone.
        self.assertRegex(run(), r'^isaret VAR, tarih: \d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2})?$')
        marker.write_text('2026-12-01 10:00\n', encoding='utf-8')
        self.assertEqual(run(), 'isaret VAR, tarih: 2026-12-01 10:00')
        marker.unlink()
        self.assertEqual(run(), 'isaret yok')

    def test_v3_installer_recognizes_updated_and_previous_v2_doctor_digests(self):
        installer = _load_module('v2_doctor_installer', ROOT / 'scripts/install_v3.py')
        hashes = installer.default_skill_hashes()
        posix_sha = installer.digest(POSIX_DOCTOR.read_bytes())
        win_sha = installer.digest(WINDOWS_DOCTOR.read_bytes())
        for root in ('.agents', '.claude'):
            allowed = hashes[root + '/skills/beyin-doktor/SKILL.md']
            self.assertIn(posix_sha, allowed)
            self.assertIn(win_sha, allowed)
            # Previous shipped hashes must remain exempt for older V2 vaults.
            self.assertIn('fd7919c86d140314de82660b2b6f428e2804c4e4d5df35e68d9904dc0ab50df5', allowed)
            self.assertIn('4b0e9aeae1067ae084380f7f179f12b9090213f3990c2973adbef999321e9a87', allowed)


if __name__ == '__main__':
    unittest.main()
