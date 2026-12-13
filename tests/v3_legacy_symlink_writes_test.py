#!/usr/bin/env python3
"""The V2 legacy writers stay inside the vault when the vault carries links.

A cloned, shared or synced vault can hold symbolic links at paths the legacy upgrade
(scripts/upgrade.sh) and the legacy session flush (template/.claude/scripts/flush.py) write
to. Neither may write through such a link: the upgrade refuses before it changes anything,
and the flush drops the summary with a recorded reason instead of appending outside.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env


ROOT = Path(__file__).resolve().parents[1]
UPGRADE = ROOT / 'scripts' / 'upgrade.sh'
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
MEMORY_DIR = '🔮 850-Companion'
SUMMARY = ('## Bağlam\nISARET-S49 kalıcı bağlam.\n## Önemli Konuşmalar\n- konuşma\n'
           '## Alınan Kararlar\n- karar\n## Öğrenilenler\n- ders\n## Yapılacaklar\n- iş\n')
EVENT_DAY = '2026-12-10'


def can_symlink(base):
    probe = Path(base) / 'symlink-probe'
    try:
        os.symlink('missing-target', probe)
    except (OSError, NotImplementedError):
        return False
    probe.unlink()
    return True


@unittest.skipIf(sys.platform == 'win32', 'upgrade.sh is the POSIX V2 upgrade; Windows used install.ps1')
@unittest.skipIf(shutil.which('bash') is None, 'needs bash')
class LegacyUpgradeLinkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-legacy-links-')
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / 'home'
        self.home.mkdir()
        self.outside = self.home / 'outside'
        self.outside.mkdir()
        self.victim = self.outside / 'shellrc'
        self.victim.write_text('# kullanicinin kendi dosyasi\nexport ONEMLI=1\n', encoding='utf-8')
        self.victim.chmod(0o644)
        self.vault = self.home / 'Belgeler' / 'Kasa'
        (self.vault / MEMORY_DIR).mkdir(parents=True)
        (self.vault / 'CLAUDE.md').write_text('# kasa\n', encoding='utf-8')
        (self.vault / MEMORY_DIR / 'Core.md').write_text('çekirdek\n', encoding='utf-8')
        for folder in ('.claude/hooks', '.claude/scripts/.state', 'knowledge', 'daily'):
            (self.vault / folder).mkdir(parents=True, exist_ok=True)

    def link(self, relative, target):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(os.path.relpath(target, path.parent), path)
        return path

    def upgrade(self, stage):
        env = inherited_env(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / '.config'),
                            GIT_CONFIG_NOSYSTEM='1', PYTHONDONTWRITEBYTECODE='1',
                            BEYIN_BACKUP_ROOT=str(self.home / 'yedek'))
        for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'BEYIN_INVOKED_BY',
                    'PYTHONPYCACHEPREFIX'):
            env.pop(key, None)
        # upgrade.sh calls a bare python3. Point it at this interpreter so a build that keeps
        # bytecode in a central cache folder (sys.pycache_prefix) cannot hide a write into the
        # vault's __pycache__.
        shim_dir = self.home / 'python-shim'
        if not shim_dir.is_dir():
            shim_dir.mkdir()
            shim = shim_dir / 'python3'
            shim.write_text('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable, encoding='utf-8')
            shim.chmod(0o755)
        env['PATH'] = str(shim_dir) + os.pathsep + env.get('PATH', '')
        return subprocess.run(['bash', str(UPGRADE), '--vault', str(self.vault), '--stage', stage],
                              cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=300)

    def assert_refused(self, result):
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertNotIn('APPLY TAMAM', output)
        self.assertIn('bağlantı', output)
        self.assertEqual(self.victim.read_text(encoding='utf-8'),
                         '# kullanicinin kendi dosyasi\nexport ONEMLI=1\n')
        self.assertEqual(self.victim.stat().st_mode & 0o777, 0o644)
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ['shellrc'])

    def test_apply_refuses_a_hook_linked_outside_the_vault(self):
        self.link('.claude/hooks/lib.sh', self.victim)
        self.assert_refused(self.upgrade('apply'))
        self.assertFalse((self.vault / '.claude/scripts/flush.py').exists())

    def test_apply_refuses_a_script_linked_outside_the_vault(self):
        self.link('.claude/scripts/graf_kontrol.py', self.victim)
        self.assert_refused(self.upgrade('apply'))

    def test_apply_refuses_a_dangling_seed_link(self):
        self.link('knowledge/log.md', self.outside / 'yeni.md')
        self.assert_refused(self.upgrade('apply'))

    def test_apply_refuses_a_linked_manifest(self):
        self.link('.claude/scripts/.state/upgrade-manifest.txt', self.victim)
        self.assert_refused(self.upgrade('apply'))

    def test_apply_refuses_a_linked_gitignore(self):
        self.link('.gitignore', self.victim)
        self.assert_refused(self.upgrade('apply'))

    def test_apply_refuses_a_linked_managed_directory(self):
        shutil.rmtree(self.vault / '.claude')
        self.link('.claude', self.outside)
        self.assert_refused(self.upgrade('apply'))

    def test_apply_refuses_a_linked_memory_rules_seed(self):
        self.link(MEMORY_DIR + '/Kurallar.md', self.outside / 'kurallar.md')
        self.assert_refused(self.upgrade('apply'))

    def test_check_reports_the_link_before_anything_changes(self):
        self.link('.claude/hooks/session-end.sh', self.victim)
        before = sorted(str(p.relative_to(self.vault)) for p in self.vault.rglob('*'))
        result = self.upgrade('check')
        self.assert_refused(result)
        self.assertIn('.claude/hooks/session-end.sh', result.stdout + result.stderr)
        self.assertEqual(sorted(str(p.relative_to(self.vault)) for p in self.vault.rglob('*')), before)

    def apply_and_fill(self):
        result = self.upgrade('apply')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # The user fills the placeholders between apply and finalize, as apply asks.
        for folder in ('knowledge', MEMORY_DIR, '.claude/skills'):
            for path in (self.vault / folder).rglob('*.md'):
                if path.is_symlink():
                    continue
                text = path.read_text(encoding='utf-8')
                if '{{' in text:
                    path.write_text(re.sub(r'\{\{[^}]*\}\}', 'dolu', text), encoding='utf-8')

    def test_apply_refuses_a_version_stamp_linked_to_an_outside_folder(self):
        self.link('.beyin-version', self.outside)
        self.assert_refused(self.upgrade('apply'))

    def test_finalize_refuses_a_version_stamp_linked_to_an_outside_folder(self):
        self.apply_and_fill()
        self.link('.beyin-version', self.outside)
        result = self.upgrade('finalize')
        self.assert_refused(result)
        self.assertIn('.beyin-version', result.stdout + result.stderr)

    def test_finalize_compile_gate_writes_no_bytecode_through_a_linked_cache(self):
        self.apply_and_fill()
        self.link('.claude/scripts/__pycache__', self.outside)
        result = self.upgrade('finalize')
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn('YÜKSELTME TAMAM', output)
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ['shellrc'])
        self.assertTrue((self.vault / '.beyin-version').is_file())
        self.assertFalse((self.vault / '.beyin-version').is_symlink())

    def test_finalize_compile_gate_still_rejects_a_broken_script(self):
        self.apply_and_fill()
        (self.vault / '.claude/scripts/compile.py').write_text('def bozuk(:\n', encoding='utf-8')
        result = self.upgrade('finalize')
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn('derlenmiyor', output)
        self.assertFalse((self.vault / '.beyin-version').exists())

    def test_apply_still_upgrades_a_vault_without_links(self):
        result = self.upgrade('apply')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('APPLY TAMAM', result.stdout)
        self.assertTrue((self.vault / '.claude/scripts/flush.py').is_file())
        self.assertTrue(os.access(self.vault / '.claude/hooks/lib.sh', os.X_OK))
        self.assertTrue((self.vault / 'knowledge/log.md').is_file())
        self.assertTrue((self.vault / 'AGENTS.md').is_symlink())
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ['shellrc'])
        again = self.upgrade('apply')
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)


class LegacyFlushLinkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-legacy-flush-')
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        if not can_symlink(base):
            self.skipTest('symbolic links are not available here')
        self.outside = base / 'outside'
        self.outside.mkdir()
        self.victim = self.outside / 'shellrc'
        self.victim.write_text('export ONEMLI=1\n', encoding='utf-8')
        self.vault = base / 'vault'
        self.scripts = self.vault / '.claude' / 'scripts'
        self.state = self.scripts / '.state'
        self.state.mkdir(parents=True)
        for name in ('flush.py', '_portalock.py'):
            shutil.copy2(SCRIPTS / name, self.scripts / name)
        self.bin = base / 'bin'
        self.bin.mkdir()
        stub = self.bin / 'claude'
        stub.write_text('#!' + sys.executable + '\nimport sys\nsys.stdin.read()\nprint('
                        + repr(SUMMARY) + ')\n', encoding='utf-8')
        stub.chmod(0o755)
        transcript = base / 'transcript.jsonl'
        transcript.write_text(
            json.dumps({'type': 'user', 'message': {'role': 'user', 'content': 'merhaba'}}) + '\n'
            + json.dumps({'type': 'assistant', 'message': {'role': 'assistant', 'content': 'selam'}})
            + '\n', encoding='utf-8')
        self.hook = base / 'hook.json'
        self.hook.write_text(json.dumps({'session_id': 's49', 'transcript_path': str(transcript)}),
                             encoding='utf-8')

    def flush(self):
        env = inherited_env(BEYIN_FAKE_NOW=EVENT_DAY + 'T10:00:00+03:00', BEYIN_FAKE_HOUR='0')
        env.pop('BEYIN_INVOKED_BY', None)
        env['PATH'] = str(self.bin) + os.pathsep + env.get('PATH', '')
        return subprocess.run([sys.executable, str(self.scripts / 'flush.py'), '--hook-input', str(self.hook),
                               '--reason', 'sessionend'],
                              cwd=str(self.vault), env=env, capture_output=True, text=True, timeout=120)

    def assert_nothing_outside(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.victim.read_text(encoding='utf-8'), 'export ONEMLI=1\n')
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ['shellrc'])
        last = json.loads((self.state / 'last-flush.json').read_text(encoding='utf-8'))
        self.assertEqual(last['status'], 'fail')

    @unittest.skipIf(sys.platform == 'win32', 'the stub model is a POSIX script')
    def test_flush_does_not_append_through_a_linked_daily_file(self):
        (self.vault / 'daily').mkdir()
        os.symlink(os.path.relpath(self.victim, self.vault / 'daily'), self.vault / 'daily' / (EVENT_DAY + '.md'))
        self.assert_nothing_outside(self.flush())

    @unittest.skipIf(sys.platform == 'win32', 'the stub model is a POSIX script')
    def test_flush_does_not_create_the_log_in_a_linked_daily_folder(self):
        os.symlink(os.path.relpath(self.outside, self.vault), self.vault / 'daily', target_is_directory=True)
        self.assert_nothing_outside(self.flush())

    @unittest.skipIf(sys.platform == 'win32', 'the stub model is a POSIX script')
    def test_flush_still_appends_to_a_real_daily_log(self):
        first = self.flush()
        self.assertEqual(first.returncode, 0, first.stderr)
        body = (self.vault / 'daily' / (EVENT_DAY + '.md')).read_text(encoding='utf-8')
        self.assertTrue(body.startswith('# Günlük Log: ' + EVENT_DAY + '\n\n## Oturumlar\n'), body)
        self.assertEqual(body.count('ISARET-S49'), 1)
        last = json.loads((self.state / 'last-flush.json').read_text(encoding='utf-8'))
        self.assertEqual(last['status'], 'ok')


if __name__ == '__main__':
    unittest.main()
