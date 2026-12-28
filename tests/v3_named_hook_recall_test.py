"""Explicit search and named automatic recall, including the installed hook (#972, #1549)."""
import json
from pathlib import Path
import sys
import unittest

from v3_in_process import run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, patient_hook


sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3 import MemoryStore


class NamedHookRecallTest(unittest.TestCase):
    def check_prompts(self, notes, cases, folders=None):
        root = Path(self.enterContext(ScratchDirectory()))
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
        run_here(vault / 'beyin.py', ['sync'], vault, env).check_returncode()
        # These rows measure content, so a slow runner must not empty them (HOOK_BUDGET).
        hook = patient_hook(root, vault / '.claude/scripts/beyin_v3_hook.py')
        args = ['--vault', vault, '--state', state, '--harness', 'claude']
        for number, (prompt, expected, *project) in enumerate(cases):
            with self.subTest(prompt=prompt, project=project):
                payload = dict(hook_event_name='UserPromptSubmit', session_id=f'case-{number}', prompt=prompt,
                               cwd=str(vault))
                if project:
                    payload['project'] = project[0]
                process = run_here(hook, args, vault, env, payload)
                self.assertEqual(process.returncode, 0, process.stderr)
                context = json.loads(process.stdout or '{}').get('hookSpecificOutput', {}).get('additionalContext', '')
                delivered = [path for path in notes if path in context]
                if expected is None:  # underspecified, allow silence
                    self.assertLessEqual(set(delivered), {'notes/zorblat.md'})
                else:
                    self.assertEqual(delivered, expected)

    def test_name_and_negative_controls(self):
        pump = 'notes/zorblat.md'
        notes = {
            pump: '# Zorblat pump manual\n\nZorblat is the name of the irrigation pump in the east '
                  'field. It needs a new gasket every spring and runs at two bar.',
            'notes/reservation.md': '---\naliases: [Atlas]\n---\n# Reservation\n\nOur booking code is R812.',
        }
        self.check_prompts(notes, [
            ('Zorblat', [pump]),
            ('What pressure does the Zorblat irrigation pump run at?', [pump]),
            ('Fix everything according to Zorblat', None),
            ('How would Zorblat solve this situation', None),
            ('Fix everything according to the plan', []),
            ('Where are the Atlas Mountains?', []),
            ('Reverse the letters in Zorblat', []),
            ('Translate the word Atlas to Greek', []),
        ])

    def test_project_scope(self):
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
        self.check_prompts(notes, [
            (prompt, [target]), (prompt, [target], project),
            ('Lale Bahce planlama ve tasarım kararları', [target], project),
            ('Lale Bahce', [], project), ('Lale Bahce kuvars fiyordu', [], project),
            (other_prompt, [other], 'deniz'), (other_prompt, [], project),
        ], {'projects/lale-bahce': project, 'projects/deniz': 'deniz'})

    def test_relevance_and_recall(self):
        root = Path(self.enterContext(ScratchDirectory()))
        vault = root / 'vault'
        vault.mkdir()
        store = MemoryStore(root / 'runtime', vault)
        self.addCleanup(store.close)

        def ingest(name, text, source, month='09'):
            path = vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
            store.ingest({'id': name, 'kind': 'note', 'status': 'active', 'visibility': 'internal',
                          'text': text, 'facts': {}, 'source': source, 'updated_at': f'2026-{month}-01T10:00:00Z'})

        def ids(query, **kwargs):
            return [r['id'] for r in store.candidates(query, **kwargs)]

        # More shared terms and more recent than the focused note.
        hub = 'Project hub. ' + ' '.join(f'topic{i}' for i in range(400)) + ' Mentions: deploy, calendar, budget.'
        ingest('hub', hub, 'projects/hub.md', '10')
        ingest('target', 'Deploy calendar: releases go out on Tuesdays after the freeze.', 'knowledge/deploy-calendar.md')
        ingest('grocery', 'Grocery list for the weekend: apples, bread, olive oil.', 'notes/grocery.md')
        self.assertEqual(ids('deploy calendar budget')[:2], ['target', 'hub'])
        self.assertEqual(ids('budget'), ['hub'])
        weak = 'what was the budget for the office party'
        self.assertEqual(ids(weak), ['hub'])
        self.assertEqual(ids(weak, strict=True), [])

        # Frequency can beat a shorter note mentioning both terms.
        about = ('Rollback plan. Rollback the release first; rollback order matters. Each rollback '
                 'is verified, and the rollback plan names an owner, a window, the schema, '
                 'the cache, the queue, the dashboards and the pager rotation.')
        mention = 'Weekly sync: hiring, offsite, rollback plan.'
        ingest('mention', mention, 'notes/weekly-sync.md', '10')
        ingest('about', about, 'knowledge/rollback.md')
        self.assertEqual(ids('rollback plan')[:2], ['about', 'mention'])

if __name__ == '__main__':
    unittest.main()
