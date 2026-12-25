"""Regression tests ensuring triage_round.py validates gh CLI arguments against injection."""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import triage_round  # noqa: E402


class TriageRoundGhArgInjectTest(unittest.TestCase):
    def _runner_fail(self, *args, **kwargs):
        raise AssertionError(f'gh runner should not have been called: {args!r}')

    def test_fetch_live_rejects_flag_or_traversal_repo(self):
        for bad_repo in ('--hostname evil.example', '-Rowner/repo', 'owner/repo/../other', 'owner/repo?x=1', 'bad', '../a/b'):
            with self.subTest(repo=bad_repo):
                with self.assertRaises(ValueError):
                    triage_round.fetch_live(repo=bad_repo, runner=self._runner_fail)

    def test_fetch_live_rejects_invalid_pr_number(self):
        def fake_runner(cmd, **kwargs):
            return subprocess.CompletedProcess(
                cmd, 0, stdout='[{"number": "1/../../admin", "title": "t"}]', stderr=''
            )
        with self.assertRaises(ValueError):
            triage_round.fetch_live(repo='owner/repo', runner=fake_runner)

    def test_apply_labels_rejects_flag_injection_label(self):
        report = {'pulls': [{'number': 42, 'label_to_add': '--body=injected'}]}
        with self.assertRaises(ValueError):
            triage_round.apply_labels(report, repo='owner/repo', runner=self._runner_fail)

    def test_apply_labels_rejects_invalid_repo_and_number(self):
        report = {'pulls': [{'number': 42, 'label_to_add': 'lane:fast'}]}
        with self.assertRaises(ValueError):
            triage_round.apply_labels(report, repo='--hostname=evil.example', runner=self._runner_fail)

        bad_num = {'pulls': [{'number': '--help', 'label_to_add': 'lane:fast'}]}
        with self.assertRaises(ValueError):
            triage_round.apply_labels(bad_num, repo='owner/repo', runner=self._runner_fail)

        bool_num = {'pulls': [{'number': True, 'label_to_add': 'lane:fast'}]}
        with self.assertRaises(ValueError):
            triage_round.apply_labels(bool_num, repo='owner/repo', runner=self._runner_fail)

    def test_apply_labels_accepts_valid_inputs(self):
        calls = []

        def fake_runner(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')

        report = {'pulls': [{'number': 7, 'label_to_add': 'lane:fast'}]}
        failures = triage_round.apply_labels(report, repo='owner-1/repo.name', runner=fake_runner)
        self.assertEqual(failures, [])
        self.assertEqual(calls, [['gh', 'pr', 'edit', '7', '--repo', 'owner-1/repo.name', '--add-label', 'lane:fast']])


if __name__ == '__main__':
    unittest.main()
