"""Exercise the opt-in documentation example without touching a user's vault."""
import json
from pathlib import Path
import re
import tempfile
import unittest

from v3_package_helpers import ROOT, inherited_env, run_python

EXAMPLE = ROOT / 'docs/v3/examples/obsidian'


class ObsidianGuideTest(unittest.TestCase):
    def test_documented_task_and_stale_revision(self):
        guide = (EXAMPLE / 'README.md').read_text(encoding='utf-8')
        create, update = [json.loads(block) for block in re.findall(
            r'```json\s*(.*?)```', guide, re.S)]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault = root / 'Bahçe örneği'
            settings = vault / '.obsidian' / 'appearance.json'
            settings.parent.mkdir(parents=True)
            original = b'{"enabledCssSnippets":["previous"]}'
            settings.write_bytes(original)
            env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1',
                                PYTHONIOENCODING='utf-8')

            def call(command, data):
                return run_python(ROOT / 'scripts/beyin_v3.py',
                                  ['--vault', vault, '--state', root / 'state',
                                   command, '--file', '-'], vault, env, data)

            task = vault / create['source']

            def metadata():
                return json.loads(task.read_text(encoding='utf-8').split('---', 2)[1])

            result = call('task-create', create)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(metadata()['kind'], 'task')
            self.assertEqual(metadata()['id'], update['id'])
            self.assertEqual(metadata()['revision'], update['expected_revision'])
            result = call('task-update', update)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(metadata()['status'], 'waiting')
            self.assertEqual(metadata()['revision'], 2)
            before = task.read_bytes()
            stale = dict(update, changes={'status': 'cancelled'})
            self.assertNotEqual(call('task-update', stale).returncode, 0)
            self.assertEqual(task.read_bytes(), before)
            self.assertEqual(settings.read_bytes(), original)

    def test_view_contract(self):
        # Check the supplied columns and status partition, not Obsidian's renderer.
        text = (EXAMPLE / 'Calisma-masasi.md').read_text(encoding='utf-8')
        tasks, knowledge = re.findall(r'```base\n(.*?)```', text, re.S)
        self.assertIn('file.inFolder("tasks")', tasks)
        self.assertIn('note.kind == "task"', tasks)
        views = tasks.split('  - type: table')[1:]
        self.assertEqual([re.findall(r'note.status == "([^"]+)"', v) for v in views],
                         [['active', 'inbox'], ['waiting', 'blocked'], ['done', 'cancelled'], []])
        for view in views:
            columns = re.findall(r'^      - (\S+)$', view, re.M)
            self.assertIn('formula.kayit', columns)
            self.assertTrue(all(c.startswith('formula.') for c in columns))
        self.assertIn('file.inFolder("knowledge/concepts")', knowledge)
        self.assertIn('file.inFolder("knowledge/connections")', knowledge)


if __name__ == '__main__':
    unittest.main()
