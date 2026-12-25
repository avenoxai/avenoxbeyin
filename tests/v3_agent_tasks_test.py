"""The agent exam of bench/agent_tasks.py. No network, login or real agent."""
from collections import Counter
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
from v3_package_helpers import inherited_env


class AgentTasksTest(unittest.TestCase):
    def test_every_answer_is_only_where_the_task_says_it_is(self):
        self.assertEqual(Counter(t.source for t in bench.TASKS), dict(note=40, project=10, outdated=10))
        self.assertEqual(len({t.key for t in bench.TASKS}), 60)
        with tempfile.TemporaryDirectory() as tmp:
            project = '\n'.join(bench.checkout(Path(tmp), 'none').values())
        for task in bench.TASKS:
            with self.subTest(task.key):
                self.assertNotEqual(task.before, task.after)
                self.assertNotIn(str(task.after), task.prompt)
                self.assertEqual(bool(task.decision), task.source != 'note')
                self.assertEqual(sum(task.topic == other.topic for other in bench.TASKS), 1)
                if isinstance(task.after, str):
                    self.assertEqual(task.after in task.body, task.source == 'note')
                    self.assertEqual(task.after in project, task.source != 'note')
                if isinstance(task.after, list) and task.source == 'note':
                    self.assertTrue(all(step in task.body.lower() for step in task.after))
                if task.source == 'project':  # its note must not answer, neither rightly nor wrongly
                    self.assertNotRegex(task.body, r'"[^"]+" (olsun|yazalım)|\d+ (saniye|saat|dakika)|\d+ TL')

    def test_the_offline_run_reports_and_goes_on_where_it_stopped(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'sonuc.jsonl'
            cmd = [sys.executable, str(ROOT / 'bench/agent_tasks.py'), '--agent', 'fake', '--task', 'baski', '--out', str(out)]
            for repeat in ('1', '2'):
                done = subprocess.run([*cmd, '--repeat', repeat], env=inherited_env(BEYIN_V3_SKIP='1'),
                                      capture_output=True, timeout=120, check=True)
            _, *rows = map(json.loads, out.read_text(encoding='utf-8').splitlines())
            self.assertEqual(Counter((r['arm'], r['grade']) for r in rows),
                             {('none', 'unchanged'): 2, ('hooks', 'pass'): 2, ('search', 'pass'): 2})
            self.assertTrue(all(r['delivered'] for r in rows if r['arm'] == 'hooks'))
            report = {k: v for line in done.stdout.splitlines() for k, v in json.loads(line).items()}
            self.assertEqual((report['complete'], report['errors']), (2, 0))
            self.assertEqual(report['note']['hooks_minus_none'], [100.0] * 3)

    def test_the_arms_differ_only_in_the_vault_and_the_added_text(self):
        task = bench.TASKS[1]
        seen = {}
        for arm in bench.ARMS:
            def inspect(cmd, *, input, cwd, env, **kwargs):
                seen[arm] = {p.relative_to(cwd).as_posix() for p in cwd.rglob('*') if p.is_file()}
                self.assertNotIn('BEYIN_VAULT', env)
                self.assertEqual(env['BEYIN_V3_SKIP'], '1')
                self.assertEqual(input.decode(), task.prompt + dict(none='', hooks='\n\nTEXT',
                                                                    search='\n\n' + bench.SEARCH)[arm])
                return subprocess.CompletedProcess(cmd, 0, stdout=task.after.encode())
            with patch.dict(os.environ, BEYIN_VAULT='outside'), patch.object(bench, 'replay', return_value='TEXT') as replay, \
                    patch.object(subprocess, 'run', inspect):
                row = bench.trial(task, arm, 1, 'fake', ['stub'], 3)
            self.assertEqual(replay.call_count, int(arm == 'hooks'))
            self.assertEqual(row['grade'], 'unchanged')  # the answer on stdout is not an edit
        self.assertEqual(seen['none'], {*bench.PROJECT, 'README.md', 'kararlar.md'})
        self.assertEqual(seen['search'], seen['hooks'])
        self.assertEqual(len(seen['search'] - seen['none']), 60)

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

    def test_a_client_failure_is_no_wrong_answer_and_its_triple_does_not_count(self):
        failures = [(subprocess.TimeoutExpired('test', 1), 'client TimeoutExpired'),
                    (subprocess.CalledProcessError(1, 'test', b'private'), 'client exit 1')]
        for failure, reason in failures:
            with patch.object(subprocess, 'run', side_effect=failure):
                row = bench.trial(bench.TASKS[0], 'none', 1, 'codex', ['test'], 1)
            self.assertEqual((row['grade'], row['error']), ('error', reason))
        for agent, bad in [('codex', '{"type":"turn.failed"}'), ('claude', '{"subtype":"success","is_error":true}')]:
            with self.assertRaises(RuntimeError):
                bench.completed(agent, bad.encode())
        rows = [dict(arm=arm, task='baski', source='note', repeat=i, grade=grade)
                for i, grades in enumerate([('wrong', 'pass', 'error'), ('pass', 'wrong', 'pass')])
                for arm, grade in zip(bench.ARMS, grades)]
        report = bench.summary(rows)
        self.assertEqual((report['complete'], report['errors']), (1, 1))
        self.assertEqual(report['all']['hooks_minus_search'], [-100.0] * 3)


if __name__ == '__main__':
    unittest.main()
