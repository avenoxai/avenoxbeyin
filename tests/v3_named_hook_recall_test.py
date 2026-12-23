"""Synthetic named-note recall and noise through the installed UserPromptSubmit hook (#972).

Run directly to print each labelled delivery. The underspecified prompts and
the short scoped lookup (#1549) measure recall without freezing current misses.
"""
import json
from pathlib import Path
import tempfile
import unittest

from v3_package_helpers import install, isolated_env, patient_hook, run_python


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


def _measure(notes, cases, folders=None):
    with tempfile.TemporaryDirectory(prefix='named-hook-') as tmp:
        root = Path(tmp)
        vault, state = root / 'vault', root / 'state'
        env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        vault.mkdir()
        install(vault, state, env).check_returncode()
        if folders:
            (vault / '.beyin-projects.json').write_text(
                json.dumps(dict(folders=folders, shared_unscoped=True)), encoding='utf-8')
        for path, body in notes.items():
            (vault / path).parent.mkdir(parents=True, exist_ok=True)
            (vault / path).write_text(body, encoding='utf-8')
        run_python(vault / 'beyin.py', ['sync'], vault, env).check_returncode()
        # These rows measure content, so a slow runner must not empty them (HOOK_BUDGET).
        hook = patient_hook(root, vault / '.claude/scripts/beyin_v3_hook.py')
        rows = []
        for number, (group, prompt, expected, project) in enumerate(cases):
            payload = dict(hook_event_name='UserPromptSubmit', session_id=f'case-{number}', prompt=prompt,
                           cwd=str(vault))
            if project:
                payload['project'] = project
            process = run_python(hook, ['--vault', vault, '--state', state, '--harness', 'claude'], vault, env, payload)
            process.check_returncode()
            output = json.loads(process.stdout or '{}').get('hookSpecificOutput', {}).get('additionalContext', '')
            rows.append(dict(group=group, prompt=prompt, expected=expected,
                             delivered=[path for path in notes if path in output]))
        return rows


def measure():
    return _measure(NOTES, [(*case, None) for case in CASES])


def measure_project():
    """Compare the same request with and without an explicit project (#1549)."""
    project = 'lale-bahce'
    target = 'projects/lale-bahce/Kararlar.md'
    other = 'projects/deniz/Kararlar.md'
    notes = {
        target: '# Lale Bahce kararlar\n\nLale Bahce planlama ve tasarım kararları.\n',
        other: '# Deniz kararlar\n\nDeniz mercan iskelesi yenileme kararları.\n',
        **{f'ortak-{i}.md': f'# Ortak kararlar {i}\n\nKararlar ve rapor {i}.\n' for i in range(10)},
    }
    prompt = 'Lale Bahce kararlar'
    other_prompt = 'Deniz mercan iskelesi yenileme'
    cases = [
        ('unscoped', prompt, target, None),
        ('scoped', prompt, target, project),
        ('specific', 'Lale Bahce planlama ve tasarım kararları', target, project),
        ('project-only', 'Lale Bahce', None, project),
        ('unrelated', 'Lale Bahce kuvars fiyordu', None, project),
        ('other-in-scope', other_prompt, other, 'deniz'),
        ('other-project', other_prompt, None, project),
    ]
    return _measure(notes, cases, {'projects/lale-bahce': project, 'projects/deniz': 'deniz'})


class NamedHookRecallTest(unittest.TestCase):
    def test_baseline_recall_and_negative_controls(self):
        for row in measure():
            with self.subTest(prompt=row['prompt']):
                if row['group'] in ('name', 'specific'):
                    self.assertIn(row['expected'], row['delivered'])
                if row['expected'] is None:
                    self.assertEqual(row['delivered'], [])

    def test_project_recall_and_negative_controls(self):
        for row in measure_project():
            with self.subTest(group=row['group']):
                if row['expected'] is None:
                    self.assertEqual(row['delivered'], [])
                elif row['group'] == 'scoped':
                    # Report this miss like the underspecified cases above. A future
                    # hit must be the requested note, not a shared or foreign match.
                    self.assertIn(row['delivered'], ([], [row['expected']]))
                else:
                    self.assertIn(row['expected'], row['delivered'])


if __name__ == '__main__':
    print(json.dumps(measure() + measure_project(), ensure_ascii=False, indent=2))
