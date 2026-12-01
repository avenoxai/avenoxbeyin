"""Synthetic named-note recall and noise through the installed UserPromptSubmit hook (#972).

Run directly to print each labelled delivery. A future scorer may improve the two
underspecified positive prompts without changing these regression assertions.
"""
import json
from pathlib import Path
import tempfile
import unittest

from v3_package_helpers import install, isolated_env, run_python


NOTES = {
    'notes/zorblat.md': '# Zorblat pump manual\n\nZorblat is the name of the irrigation pump in the east '
                        'field. It needs a new gasket every spring and runs at two bar.',
    'notes/reservation.md': '---\naliases: [Atlas]\n---\n# Reservation\n\nOur booking code is R812.',
}
CASES = [
    ('name', 'Zorblat', 'notes/zorblat.md'),
    ('specific', 'What pressure does the Zorblat irrigation pump run at?', 'notes/zorblat.md'),
    ('underspecified', 'Fix everything according to Zorblat', 'notes/zorblat.md'),
    ('underspecified', 'How would Zorblat solve this situation', 'notes/zorblat.md'),
    ('unrelated', 'Fix everything according to the plan', None),
    ('homonym', 'Where are the Atlas Mountains?', None),
    ('literal', 'Reverse the letters in Zorblat', None),
    ('literal', 'Translate the word Atlas to Greek', None),
]


def measure():
    with tempfile.TemporaryDirectory(prefix='named-hook-') as tmp:
        root = Path(tmp)
        vault, state = root / 'vault', root / 'state'
        env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        (vault / 'notes').mkdir(parents=True)
        install(vault, state, env).check_returncode()
        for path, body in NOTES.items():
            (vault / path).write_text(body, encoding='utf-8')
        run_python(vault / 'beyin.py', ['sync'], vault, env).check_returncode()
        rows = []
        for number, (group, prompt, expected) in enumerate(CASES):
            payload = dict(hook_event_name='UserPromptSubmit', session_id=f'case-{number}', prompt=prompt,
                           cwd=str(vault))
            process = run_python(vault / '.claude/scripts/beyin_v3_hook.py',
                                 ['--vault', vault, '--state', state, '--harness', 'claude'], vault, env, payload)
            process.check_returncode()
            output = json.loads(process.stdout or '{}').get('hookSpecificOutput', {}).get('additionalContext', '')
            rows.append(dict(group=group, prompt=prompt, expected=expected,
                             delivered=[path for path in NOTES if path in output]))
        return rows


class NamedHookRecallTest(unittest.TestCase):
    def test_baseline_recall_and_negative_controls(self):
        for row in measure():
            with self.subTest(prompt=row['prompt']):
                if row['group'] in ('name', 'specific'):
                    self.assertIn(row['expected'], row['delivered'])
                if row['expected'] is None:
                    self.assertEqual(row['delivered'], [])


if __name__ == '__main__':
    print(json.dumps(measure(), ensure_ascii=False, indent=2))
