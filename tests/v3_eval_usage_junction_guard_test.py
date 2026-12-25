"""Regression tests ensuring evaluate_v3_usage.py blocks NTFS junctions/reparse points."""
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import evaluate_v3_usage as eval_usage  # noqa: E402


class EvalUsageJunctionGuardTest(unittest.TestCase):
    def test_transcripts_skips_reparse_point_parent_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            projects = root / 'projects'
            projects.mkdir()
            normal = projects / 'normal.jsonl'
            normal.write_text('{}\n', encoding='utf-8')
            session_dir = projects / 'sess-junction'
            sub_dir = session_dir / 'subagents'
            sub_dir.mkdir(parents=True)
            linked = sub_dir / 'agent.jsonl'
            linked.write_text('{}\n', encoding='utf-8')

            real_lstat = os.lstat

            def fake_lstat(path):
                info = real_lstat(path)
                if Path(path) == session_dir:
                    return mock.Mock(
                        st_mode=stat.S_IFDIR | 0o755,
                        st_reparse_tag=0xA0000003,  # IO_REPARSE_TAG_MOUNT_POINT (junction)
                    )
                return info

            with mock.patch.object(os, 'lstat', side_effect=fake_lstat):
                found = [p for p, _ in eval_usage.transcripts(projects, since=None)]

            self.assertEqual(found, [normal])

    def test_transcripts_skips_real_windows_junction(self):
        if os.name != 'nt':
            self.skipTest('Windows NTFS junction test')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / 'outside'
            sub_out = outside / 'subagents'
            sub_out.mkdir(parents=True)
            (sub_out / 'secret.jsonl').write_text('{"secret": true}\n', encoding='utf-8')

            projects = root / 'projects'
            projects.mkdir()
            ok_file = projects / 'ok.jsonl'
            ok_file.write_text('{}\n', encoding='utf-8')
            junction = projects / 'linked-sess'
            res = subprocess.run(
                ['cmd', '/c', 'mklink', '/J', str(junction), str(outside)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                self.skipTest(f'mklink /J unavailable: {res.stderr}')

            found = [p for p, _ in eval_usage.transcripts(projects, since=None)]
            self.assertEqual(found, [ok_file])

    def test_hermes_turns_rejects_reparse_point_pin_and_turns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / 'vault'
            state = root / 'state'
            vault.mkdir()
            state.mkdir()
            pin = vault / '.beyin-runtime.json'
            pin.write_text('{"state": "' + str(state).replace('\\', '\\\\') + '"}', encoding='utf-8')
            turns = state / 'hermes-turns.json'
            turns.write_text('{"s1": {}}', encoding='utf-8')

            real_lstat = os.lstat

            def fake_lstat(path):
                info = real_lstat(path)
                if Path(path) in (pin, turns):
                    return mock.Mock(
                        st_mode=stat.S_IFREG | 0o600,
                        st_reparse_tag=0xA000000C,
                    )
                return info

            with mock.patch.object(os, 'lstat', side_effect=fake_lstat):
                self.assertEqual(eval_usage._hermes_served_keys(vault), set())


if __name__ == '__main__':
    unittest.main()
