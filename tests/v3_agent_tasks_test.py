"""File-based agent experiment. No network, login or real agent required."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bench'))
import agent_tasks as bench
import fake_agent
from v3_package_helpers import inherited_env


class AgentTasksTest(unittest.TestCase):
    def test_tasks(self):
        self.assertEqual(len(bench.TASKS), 40)
        self.assertEqual(len({t.key for t in bench.TASKS}), 40)
        self.assertEqual(sum(t.topic in t.prompt for t in bench.TASKS), 20)
        self.assertEqual({t.kind for t in bench.TASKS}, {'decision', 'lesson', 'preference'})
        for task in bench.TASKS:
            with self.subTest(task.key):
                self.assertNotEqual(task.before, task.after)
                public = task.prompt + bench.README + json.dumps(bench.PROJECT, ensure_ascii=False)
                self.assertNotIn(task.after, [v for obj in bench.PROJECT.values() for v in obj.values()])
                self.assertNotIn(str(task.after), task.prompt)
                self.assertNotIn(task.body.split('`')[1], public)
                self.assertEqual(fake_agent.convert(task.body.split('`')[1]), task.after)
                self.assertEqual(sum(task.topic in other.note for other in bench.TASKS), 1)

    def test_fake_cli(self):
        result = subprocess.run([sys.executable, str(ROOT / 'bench/agent_tasks.py'), '--task', 'baski', '--repeat', '2'],
                                env=inherited_env(BEYIN_V3_SKIP='1'), capture_output=True, timeout=120, check=True)
        setup, *rows, summary = map(json.loads, result.stdout.splitlines())
        self.assertEqual(setup['agent'], 'fake')
        self.assertEqual([r['arm'] for r in rows], ['none', 'hooks', 'search', 'hooks', 'search', 'none'])
        self.assertEqual({r['arm']: r['grade'] for r in rows},
                         dict(none='unchanged', hooks='pass', search='pass'))
        self.assertEqual(summary['complete'], 2)
        self.assertEqual(summary['delivered'], 2)
        self.assertEqual(summary['named']['passes'], dict(none=0, hooks=2, search=2))
        self.assertEqual(summary['described']['complete'], 0)
        self.assertEqual(summary['hooks_vs_none']['wins'], 2)
        self.assertEqual(summary['hooks_vs_search']['wins'], 0)
        self.assertNotIn(bench.TASKS[0].after, result.stdout.decode())

    def test_no_silent_search_or_answer_key_on_a_hook_miss(self):
        task = bench.TASKS[0]
        cmd = bench.command('fake', None)
        for note, grade in [('', 'unchanged'), (f'# {task.topic}\n`Başka bir yazı`', 'wrong')]:
            context = json.dumps({'records': [dict(text=note)] if note else []})
            with patch.object(bench, 'replay', return_value=(context, .25)):
                row = bench.trial(task, 'hooks', 1, 'fake', cmd, 30)
            self.assertFalse(row['delivered'])
            self.assertEqual(row['grade'], grade)
            self.assertGreaterEqual(row['ms'], 250)

    def test_same_project_with_only_the_intended_extra_input(self):
        task = bench.TASKS[1]
        seen = {}
        for arm in bench.ARMS:
            def inspect(cmd, *, input, cwd, env, **kwargs):
                seen[arm] = {p.relative_to(cwd) for p in cwd.rglob('*') if p.is_file()}
                self.assertNotIn('BEYIN_VAULT', env)
                self.assertNotIn('OPENAI_API_KEY', env)
                self.assertEqual(env['BEYIN_V3_SKIP'], '1')
                self.assertEqual(input.decode(), task.prompt + dict(none='', hooks='\n\nTEXT',
                                                                     search='\n\n' + bench.SEARCH)[arm])
                return subprocess.CompletedProcess(cmd, 0, stdout=task.after.encode())

            with patch.dict(os.environ, BEYIN_VAULT='outside', OPENAI_API_KEY='outside'), \
                    patch.object(bench, 'replay', return_value=('TEXT', 0)) as replay, \
                    patch.object(subprocess, 'run', inspect):
                row = bench.trial(task, arm, 1, 'fake', ['stub'], 3)
                self.assertEqual(replay.call_count, int(arm == 'hooks'))
                self.assertEqual(row['grade'], 'unchanged')  # stdout even contained the answer
        self.assertEqual(seen['none'], {Path(name) for name in [*bench.PROJECT, 'README.md']})
        self.assertEqual(seen['search'], seen['hooks'])
        self.assertEqual(len(seen['search'] - seen['none']), 40)

    def test_grade(self):
        task = next(t for t in bench.TASKS if t.key == 'havale')
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            files = bench.checkout(work, 'search')
            path = work / task.file
            expected = {**bench.PROJECT[task.file], task.key: task.after}
            correct = json.dumps(expected, sort_keys=True)
            for text, grade in [(correct, 'pass'), ('{', 'invalid'), ('{"havale":0,' + correct[1:], 'invalid'),
                                (json.dumps({task.key: task.after}), 'wrong'),
                                (json.dumps(dict(expected, barkod=True)), 'wrong')]:
                path.write_text(text, encoding='utf-8')
                self.assertEqual(bench.grade(work, files, task), grade)
            path.write_text(correct, encoding='utf-8')
            (work / 'kasa/notes/01.md').write_bytes(b'changed')
            self.assertEqual(bench.grade(work, files, task), 'collateral')
            path.unlink()
            self.assertEqual(bench.grade(work, files, task), 'missing')

    def test_real_client_contracts_without_real_clients(self):
        with patch.object(bench.shutil, 'which', side_effect=lambda name: name):
            codex = bench.command('codex', 'test')
            claude = bench.command('claude', 'test')
        self.assertEqual(codex[:2], ['codex', 'exec'])
        self.assertIn('workspace-write', codex)
        self.assertIn('features.hooks=false', codex)
        self.assertIn('--ignore-user-config', codex)
        self.assertEqual(claude[:2], ['claude', '-p'])
        self.assertIn('--restricted', claude)
        self.assertIn('--strict-mcp-config', claude)
        # Stand in for both executables. Read stdin and edit the real scratch project.
        for cmd, ok, failed in [(codex, '{"type":"turn.completed"}', '{"type":"turn.failed"}'),
                                (claude, '{"subtype":"success"}', '{"subtype":"success","is_error":true}')]:
            self.assertFalse(bench.completed(cmd[0], failed.encode()))
            stub = [sys.executable, '-c', 'import runpy, sys; runpy.run_path(sys.argv[1], run_name="__main__"); '
                    'print(sys.argv[2])', str(ROOT / 'bench/fake_agent.py'), ok, *cmd[1:]]
            row = bench.trial(bench.TASKS[0], 'search', 1, cmd[0], stub, 30)
            self.assertEqual(row['grade'], 'pass')

    def test_client_failures_are_not_wrong_answers(self):
        for failure, reason in [(subprocess.TimeoutExpired('test', 1), 'client TimeoutExpired'),
                                (subprocess.CalledProcessError(1, 'test', b'status 401 Unauthorized: private'),
                                 'client HTTP 401')]:
            with patch.object(subprocess, 'run', side_effect=failure):
                row = bench.trial(bench.TASKS[0], 'none', 1, 'codex', ['test'], 1)
            self.assertEqual((row['grade'], row['error']), ('error', reason))
            self.assertNotIn('private', json.dumps(row))

    def test_only_complete_triples_count(self):
        rows = [dict(arm=arm, task='baski', repeat=i, grade=grade, ms=1, delivered=False, named=True)
                for i, grades in enumerate([('wrong', 'pass', 'error'), ('pass', 'wrong', 'pass')])
                for arm, grade in zip(bench.ARMS, grades)]
        report = bench.summary(rows)
        self.assertEqual((report['complete'], report['errors']), (1, 1))
        self.assertEqual(report['passes'], dict(none=1, hooks=0, search=1))
        self.assertEqual(report['hooks_vs_search'], dict(wins=0, losses=1, ties=0))


if __name__ == '__main__':
    unittest.main()
