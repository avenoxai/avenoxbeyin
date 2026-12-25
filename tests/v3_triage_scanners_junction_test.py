"""Regression tests for NTFS junction/reparse-point escapes in triage scanners."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'))
import beyin_v3_triage as triage


def _create_junction(link: Path, target: Path) -> None:
    proc = subprocess.run(
        ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f'mklink /J failed: {proc.stdout} {proc.stderr}')


def _remove_junction(link: Path) -> None:
    if link.exists() or link.is_symlink():
        subprocess.run(['cmd', '/c', 'rmdir', str(link)], capture_output=True, check=False)


class TriageScannersJunctionTest(unittest.TestCase):
    NOW = 1798192800.0  # 2026-12-25 UTC

    @unittest.skipUnless(sys.platform == 'win32', 'NTFS junctions require Windows')
    def test_stale_tasks_knowledge_digest_and_threads_skip_ntfs_junction_to_private(self):
        with tempfile.TemporaryDirectory(prefix='beyin-triage-junc-') as raw:
            base = Path(raw)
            vault = base / 'vault'
            state = base / 'state'
            private = vault / 'private'
            tasks = vault / 'tasks'
            knowledge = vault / 'knowledge'
            companion = vault / '850-Companion'
            for folder in (private, tasks, knowledge, state):
                folder.mkdir(parents=True, exist_ok=True)

            (private / 'secret-task.md').write_text(
                '---\nkind: task\nstatus: active\ncreated_at: 2020-01-01\ntitle: SECRET_TASK_TITLE\n---\nbody\n',
                encoding='utf-8',
            )
            (private / 'secret-note.md').write_text(
                '---\ntitle: SECRET_NOTE_TITLE\ncreated: 2026-12-24\n---\nbody\n',
                encoding='utf-8',
            )
            (private / 'Threads.md').write_text(
                '## Active Threads\n### SECRET_THREAD_TITLE\n2020-01-01\n',
                encoding='utf-8',
            )
            (tasks / 'public-task.md').write_text(
                '---\nkind: task\nstatus: active\ncreated_at: 2020-01-01\ntitle: PUBLIC_TASK_TITLE\n---\nbody\n',
                encoding='utf-8',
            )
            (knowledge / 'public-note.md').write_text(
                '---\ntitle: PUBLIC_NOTE_TITLE\ncreated: 2026-12-24\n---\nbody\n',
                encoding='utf-8',
            )

            task_junction = tasks / 'ext_link'
            knowledge_junction = knowledge / 'ext_link'
            _create_junction(task_junction, private)
            _create_junction(knowledge_junction, private)
            _create_junction(companion, private)
            try:
                tasks_report = triage.scan_stale_tasks(vault, self.NOW, state=state)
                task_titles = [item['title'] for item in tasks_report['stale_tasks']]
                self.assertIn('PUBLIC_TASK_TITLE', task_titles)
                self.assertNotIn('SECRET_TASK_TITLE', task_titles)
                self.assertFalse(any('ext_link' in item['path'] for item in tasks_report['stale_tasks']))
                self.assertFalse(any('ext_link' in item['path'] for item in tasks_report['undated_tasks']))

                digest_report = triage.scan_knowledge_digest(vault, self.NOW, state=state)
                digest_titles = [item['title'] for item in digest_report['items']]
                self.assertIn('PUBLIC_NOTE_TITLE', digest_titles)
                self.assertNotIn('SECRET_NOTE_TITLE', digest_titles)
                self.assertFalse(any('ext_link' in item['path'] for item in digest_report['items']))

                threads_report = triage.scan_stale_threads(vault, self.NOW, state=state)
                self.assertEqual(threads_report['stale_count'], 0)
                self.assertEqual(threads_report['status'], 'unavailable')
                self.assertEqual(threads_report['reason'], 'unsafe_source')
            finally:
                _remove_junction(task_junction)
                _remove_junction(knowledge_junction)
                _remove_junction(companion)

    @unittest.skipUnless(sys.platform == 'win32', 'NTFS junctions require Windows')
    def test_stale_tasks_skips_top_level_ntfs_junction_outside_vault(self):
        with tempfile.TemporaryDirectory(prefix='beyin-triage-ext-') as raw:
            base = Path(raw)
            vault = base / 'vault'
            state = base / 'state'
            outside = base / 'outside'
            for folder in (vault, state, outside):
                folder.mkdir(parents=True, exist_ok=True)
            (outside / 'ext-task.md').write_text(
                '---\nkind: task\nstatus: active\ncreated_at: 2020-01-01\ntitle: OUTSIDE_TASK\n---\nbody\n',
                encoding='utf-8',
            )
            tasks_junction = vault / 'tasks'
            _create_junction(tasks_junction, outside)
            try:
                tasks_report = triage.scan_stale_tasks(vault, self.NOW, state=state)
                self.assertEqual(tasks_report['open_count'], 0)
                self.assertEqual(tasks_report['stale_count'], 0)
            finally:
                _remove_junction(tasks_junction)


if __name__ == '__main__':
    unittest.main()
