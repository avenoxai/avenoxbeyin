"""Lint and audit read only regular Markdown files, and never block on one.

A named pipe or another special file with a .md name in the vault must not stall `lint`,
`audit` or the MOC index; sync already treats such an entry as a missing source.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import tracemalloc
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env, install

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_audit as audit
import beyin_v3_lint as linter

BODY = 'database deployment protocol testing configuration pipeline reliability\n'


class LintAuditRegularFilesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='lint-audit-regular-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()

    def write(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes need a POSIX filesystem')
    def test_installed_lint_audit_and_moc_finish_with_a_named_pipe_note(self):
        env = inherited_env(HOME=str(self.root / 'home'), USERPROFILE=str(self.root / 'home'),
                            XDG_CONFIG_HOME=str(self.root / 'config'),
                            XDG_DATA_HOME=str(self.root / 'data'),
                            XDG_STATE_HOME=str(self.root / 'xdg-state'),
                            XDG_CACHE_HOME=str(self.root / 'cache'),
                            BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1', PYTHONDONTWRITEBYTECODE='1')
        installed = install(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        self.write('notes/a.md', '# A\n[[missing]]\n' + BODY)
        self.write('notes/b.md', '# B\n' + BODY)
        os.mkfifo(self.vault / 'notes/pipe.md')
        os.mkfifo(self.vault / 'pipe.md')
        runs = {
            'lint': ['lint', '--json'],
            'audit': ['audit', '--json'],
            'moc': ['moc', '--folder', 'notes'],
        }
        for name, argv in runs.items():
            with self.subTest(command=name):
                try:
                    result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *argv],
                                            cwd=self.vault, env=env, capture_output=True,
                                            text=True, encoding='utf-8', timeout=90)
                except subprocess.TimeoutExpired:
                    self.fail(f'{name} blocked on a named pipe with a .md name')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                if name == 'moc':
                    continue
                report = json.loads(result.stdout)
                if name == 'lint':
                    self.assertEqual(report['broken_links_count'], 1)
                    self.assertNotIn('pipe.md', json.dumps(report))
                elif name == 'audit':
                    self.assertEqual(report['notes_scanned'], 3)
        moc = (self.vault / 'notes/MOC.md').read_text(encoding='utf-8')
        self.assertIn('[[notes/a', moc.replace('\\', '/'))
        self.assertNotIn('pipe', moc)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes need a POSIX filesystem')
    def test_named_pipe_note_is_skipped_without_blocking(self):
        self.write('knowledge/a.md', BODY)
        self.write('knowledge/b.md', BODY)
        pipe = self.vault / 'knowledge/pipe.md'
        os.mkfifo(pipe)
        outcome = {}

        def scan():
            outcome['lint'] = linter._note_metadata(self.vault, pipe, include_withheld=True)
            outcome['audit'] = audit._auditable(pipe, 'knowledge/pipe.md', strict=True)
            outcome['scan'] = sorted(c['path'] for c in audit.scan_audit_candidates(self.vault, strict=True))
            outcome['index'] = sorted(linter.build_vault_index(self.vault)['by_rel'].values())

        worker = threading.Thread(target=scan, daemon=True)
        worker.start()
        worker.join(60)
        if worker.is_alive():
            # Release a reader stuck in open() so the daemon thread can finish.
            try:
                os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
            except OSError:
                pass
            self.fail('reading a named pipe with a .md name blocked')
        self.assertIsNone(outcome['lint'])
        self.assertIsNone(outcome['audit'])
        self.assertEqual(outcome['scan'], ['knowledge/a.md', 'knowledge/b.md'])
        self.assertEqual(outcome['index'], ['knowledge/a.md', 'knowledge/b.md'])

    def test_oversized_note_is_not_read_into_lint_or_audit(self):
        self.write('knowledge/a.md', '# A\n[[big]]\n' + BODY)
        self.write('knowledge/b.md', BODY)
        big = self.write('knowledge/big.md', '# Big\nPRIVATE-SIZE-CANARY [[missing]]\n' + BODY * 40)
        limit = 1024
        self.assertGreater(big.stat().st_size, limit)
        with patch.object(linter, 'NOTE_READ_MAX_BYTES', limit), \
                patch.object(audit, 'NOTE_READ_MAX_BYTES', limit):
            report = linter.lint_vault(self.vault)
            scanned = audit.scan_audit_candidates(self.vault, strict=True)
            memory = audit.audit_memory(self.vault)
        # The note exists, so a link to it is not broken; its own body is never checked.
        self.assertEqual(report['broken_links_count'], 0)
        self.assertEqual(report['withheld_targets_count'], 1)
        self.assertNotIn('PRIVATE-SIZE-CANARY', json.dumps(report))
        self.assertEqual(sorted(c['path'] for c in scanned), ['knowledge/a.md', 'knowledge/b.md'])
        self.assertEqual(memory['notes_scanned'], 2)
        self.assertNotIn('PRIVATE-SIZE-CANARY', json.dumps(memory))

    def test_small_note_does_not_allocate_the_size_cap(self):
        note = self.write('knowledge/a.md', '# A\n' + BODY)
        tracemalloc.start()
        try:
            text = linter._read_note_text(note)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(text, '# A\n' + BODY)
        self.assertLess(peak, 1024 * 1024)

    def test_note_growing_after_the_size_check_is_read_whole_and_stays_bounded(self):
        real = os.fstat
        for extra, limit in ((BODY * 20, 1024 * 1024), (BODY * 20, 1024)):
            with self.subTest(limit=limit):
                note = self.write('knowledge/a.md', '# A\n')

                def grow(descriptor):
                    info = real(descriptor)
                    with open(note, 'ab') as handle:
                        handle.write(extra.encode('utf-8'))
                    return info

                with patch.object(linter, 'NOTE_READ_MAX_BYTES', limit), patch.object(linter.os, 'fstat', grow):
                    if limit == 1024:
                        with self.assertRaises(linter._NoteTooLarge):
                            linter._read_note_text(note)
                    else:
                        self.assertEqual(linter._read_note_text(note), '# A\n' + extra)

    def test_regular_notes_read_as_before(self):
        self.write('knowledge/a.md', '﻿---\r\ntitle: A\r\nvisibility: internal\r\n---\r\n# A\r\n[[b]]\r\n')
        self.write('knowledge/b.md', '# B\r\n[[missing]]\r\n')
        metadata, body, text = linter._note_metadata(self.vault, self.vault / 'knowledge/a.md',
                                                     include_content=True)
        self.assertEqual(metadata.get('title'), 'A')
        self.assertNotIn('\r', text)
        self.assertFalse(text.startswith('﻿'))
        report = linter.lint_vault(self.vault)
        self.assertEqual(report['broken_links_count'], 1)
        self.assertEqual(report['scanned_files_count'], 2)


if __name__ == '__main__':
    unittest.main()
