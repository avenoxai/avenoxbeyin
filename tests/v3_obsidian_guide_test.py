"""Exercise the opt-in documentation example without touching a user's vault."""
import json
from pathlib import Path
import re
import shlex
import tempfile
import unittest

from v3_in_process import run_here
from v3_package_helpers import ROOT, inherited_env, run_python

EXAMPLE = ROOT / 'docs/v3/examples/obsidian'


class ObsidianGuideTest(unittest.TestCase):
    def test_documented_task_and_stale_revision(self):
        guide = (EXAMPLE / 'README.md').read_text(encoding='utf-8')
        create, update = [json.loads(block) for block in re.findall(
            r'```json\s*(.*?)```', guide, re.S)]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            vault = root / 'Bahçe örneği'
            settings = vault / '.obsidian' / 'appearance.json'
            settings.parent.mkdir(parents=True)
            previous = {
                settings: b'{"enabledCssSnippets":["previous"]}',
                vault / '.obsidian' / 'snippets' / 'custom.css': b'/* existing */',
                vault / 'Şablonlar' / 'Yeni iş.md': b'---\nstatus: active\n---\n',
                vault / 'Çalışma' / 'Pano.md': b'# Existing dashboard\n',
            }
            for path, data in previous.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1',
                                PYTHONIOENCODING='utf-8')

            def run(*args, data=None):
                return run_here(ROOT / 'scripts/beyin_v3.py',
                                ['--vault', vault, '--state', root / 'state', *args], vault, env, data)

            def call(command, data):
                return run(command, '--file', '-', data=data)

            task = vault / create['source']

            def metadata():
                return json.loads(task.read_text(encoding='utf-8').split('---', 2)[1])

            # Follow the example in reading order, using the files a reader saves.
            for name, data in [('is.json', create), ('degisiklik.json', update)]:
                (vault / name).write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            first, check, update_task = map(shlex.split, re.findall(r'`python3 beyin\.py ([^`]+)`', guide))
            result = run(*first)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(task.is_file(), first)
            self.assertEqual(metadata()['kind'], 'task')
            self.assertEqual(metadata()['id'], update['id'])
            self.assertEqual(metadata()['revision'], update['expected_revision'])
            history = run(*check)
            self.assertEqual(history.returncode, 0, history.stderr)
            self.assertEqual(json.loads(history.stdout)[-1]['revision'], update['expected_revision'])
            result = run(*update_task)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(metadata()['status'], 'waiting')
            self.assertEqual(metadata()['revision'], 2)
            before = task.read_bytes()
            stale = dict(update, changes={'status': 'cancelled'})
            self.assertNotEqual(call('task-update', stale).returncode, 0)
            self.assertEqual(task.read_bytes(), before)
            # An Obsidian edit advances the effective revision without touching metadata.
            task.write_bytes(before + b'\nManual edit\n')
            history = run(*check)
            self.assertEqual(history.returncode, 0, history.stderr)
            latest = json.loads(history.stdout)[-1]
            self.assertEqual(latest['record_id'], update['id'])
            self.assertGreater(latest['revision'], metadata()['revision'])
            change = dict(update, changes={'status': 'active'},
                          expected_revision=metadata()['revision'])
            self.assertNotEqual(call('task-update', change).returncode, 0)
            change['expected_revision'] = latest['revision']
            result = call('task-update', change)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b'Manual edit', task.read_bytes())
            before = task.read_bytes()
            # Apply the optional files under fresh names as the guide describes.
            board = vault / 'Çalışma' / 'İzleme.md'
            snippet = settings.parent / 'snippets' / 'demo.css'
            for target, source in [(board, 'Calisma-masasi.md'), (snippet, 'sol-panel.css')]:
                with target.open('xb') as stream:
                    stream.write((EXAMPLE / source).read_bytes())
            for target in (board, snippet):
                target.unlink()
            for path, data in previous.items():
                self.assertEqual(path.read_bytes(), data)
            self.assertEqual(task.read_bytes(), before)

    def test_view_contract(self):
        # Check the supplied columns and status partition, not Obsidian's renderer.
        text = (EXAMPLE / 'Calisma-masasi.md').read_text(encoding='utf-8')
        tasks, knowledge = re.findall(r'```base\n(.*?)```', text, re.S)
        self.assertIn('file.inFolder("tasks")', tasks)
        self.assertIn('note.kind == "task"', tasks)
        self.assertIn("kayit: 'file.asLink(file.path)'", tasks)
        views = tasks.split('  - type: table')[1:]
        self.assertEqual([re.findall(r'note.status == "([^"]+)"', v) for v in views],
                         [['active', 'inbox'], ['waiting', 'blocked'], ['done', 'cancelled'], []])
        self.assertNotIn('filters:', views[-1])
        for view in views:
            columns = re.findall(r'^      - (\S+)$', view, re.M)
            self.assertIn('formula.kayit', columns)
            self.assertTrue(all(c.startswith('formula.') for c in columns))
        self.assertIn('file.inFolder("knowledge/concepts")', knowledge)
        self.assertIn('file.inFolder("knowledge/connections")', knowledge)


if __name__ == '__main__':
    unittest.main()
