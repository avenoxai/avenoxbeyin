"""Regression tests for audit_memory() excluded_dirs enforcement and fail-closed exclusions."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_audit as audit  # noqa: E402


SHARED_BODY = (
    "---\n"
    "title: Alpha Beta Gamma Delta Epsilon Zeta\n"
    "status: active\n"
    "---\n"
    "# Alpha Beta Gamma Delta Epsilon Zeta\n\n"
    "alpha beta gamma delta epsilon zeta eta theta iota kappa.\n"
)


class AuditExcludedDirsGuardTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-audit-excl-')
        self.root = Path(self._tmp.name)
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        (self.vault / 'public.md').write_text(SHARED_BODY, encoding='utf-8')
        excluded_dir = self.vault / 'ExcludedProject'
        excluded_dir.mkdir()
        (excluded_dir / 'secret.md').write_text(SHARED_BODY, encoding='utf-8')

    def tearDown(self):
        self._tmp.cleanup()

    def _write_exclusions(self, excluded_dirs):
        payload = {'excluded_dirs': excluded_dirs}
        (self.state / 'index.json').write_text(json.dumps(payload), encoding='utf-8')

    def test_target_file_in_excluded_dir_is_rejected(self):
        self._write_exclusions(['ExcludedProject'])
        with self.assertRaises(ValueError):
            audit.audit_memory(
                self.vault,
                state=self.state,
                target_file='ExcludedProject/secret.md',
                threshold=0.1,
                min_shared=2,
            )

    def test_corrupt_index_json_fails_closed(self):
        (self.state / 'index.json').write_text('{not valid json', encoding='utf-8')
        with self.assertRaises(ValueError):
            audit.scan_audit_candidates(self.vault, state=self.state, strict=True)

    def test_exclusions_exception_fails_closed(self):
        self._write_exclusions(['ExcludedProject'])
        with mock.patch('beyin_v3_index.exclusions', side_effect=RuntimeError('boom')):
            with self.assertRaises(ValueError):
                audit.scan_audit_candidates(self.vault, state=self.state, strict=True)

    def test_valid_target_outside_excluded_dir_still_works(self):
        self._write_exclusions(['ExcludedProject'])
        report = audit.audit_memory(
            self.vault,
            state=self.state,
            target_file='public.md',
            threshold=0.1,
            min_shared=2,
        )
        self.assertEqual(report['target'], 'public.md')
        self.assertEqual(report['notes_scanned'], 1)
        self.assertEqual(report['findings'], [])


if __name__ == '__main__':
    unittest.main()
