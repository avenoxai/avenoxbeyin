"""Six sessions in a fresh installation, one process per command. Synthetic user decisions only.

The person supplies the preference, confirms the change and writes the concept.
This is not an evaluation of an agent's ability to infer those choices from chat.
"""
import json
from pathlib import Path
import tempfile
import unittest

from v3_package_helpers import install, isolated_env, patient_hook, run_python, snapshot, warm_installed_runtime


class LearningJourneyTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='v3-learning-journey-')
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
        install(self.vault, self.state, self.env).check_returncode()
        warm_installed_runtime(self.vault)

    def cli(self, *args):
        call = run_python(self.vault / 'beyin.py', [*args, '--json'], self.vault, self.env)
        self.assertEqual(call.returncode, 0, (args[0], call.stderr[:180], call.stdout[:180]))
        return json.loads(call.stdout)

    def submit(self, ident, summary, *refs, session=None):
        options = [item for ref in refs for item in ('--ref', ref)]
        return self.cli('receipt', '--event-id', ident, '--session', session or ident, '--harness', 'claude',
                        '--summary', summary, *options)

    def hook(self, session, **kwargs):
        script = patient_hook(self.vault.parent, self.vault / '.claude/scripts/beyin_v3_hook.py')
        event = dict(hook_event_name='UserPromptSubmit', session_id=session,
                     event_id='turn-' + session, cwd=str(self.vault), **kwargs)
        call = run_python(script, ['--vault', self.vault, '--state', self.state, '--harness', 'codex'],
                          self.vault, self.env, event)
        call.check_returncode()
        self.assertFalse((self.state / 'hook-error.json').exists())
        return json.loads(call.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

    def test_repeat_correction_project_opt_out_and_fresh_recall(self):
        # Two wordings, deliberately recorded with the same declaration. Different
        # wording without that common label is not a machine-confirmed equivalence.
        evidence = 'notes/brief.md'
        note = self.vault / evidence
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text('Rapor biçimi için görüşme notu.\n', encoding='utf-8')
        lesson = 'Öğrenilen: Haftalık rapor biçimi CSV.'
        self.submit('first', 'Tablo gönder.\n' + lesson, evidence)
        self.submit('again', 'Aynı biçimi kullan.\n' + lesson, evidence)
        before = snapshot(self.vault)
        report = self.cli('learn', '--review')
        self.assertEqual((report['pending'], report['items'][0]['session_count']), (1, 2))
        self.assertNotIn('CSV', json.dumps(report))
        self.assertEqual(snapshot(self.vault), before)

        # Explicit authoring: a concept closes this exact group. A change edits
        # that one concept, leaving the earlier evidence and its history intact.
        concept = 'knowledge/concepts/digest.md'
        target = self.vault / concept
        target.parent.mkdir(parents=True, exist_ok=True)
        prefix = '---\nid: digest-format\nkind: preference\n---\nHaftalık rapor biçimi '
        target.write_text(prefix + 'CSV.\n', encoding='utf-8')
        self.submit('distil', lesson, evidence, concept, session='again')
        self.assertEqual(self.cli('learn', '--review')['pending'], 0)
        target.write_text(prefix + 'PDF.\n', encoding='utf-8')
        self.submit('correction', 'Öğrenilen: Haftalık rapor biçimi PDF.', evidence, concept)
        self.assertEqual(self.cli('learn', '--review')['pending'], 0)
        self.assertEqual(list(target.parent.glob('digest*.md')), [target])

        # One shared evidence path must not let the receipt decide two scopes.
        rule = 'projects/liman/export.md'
        project_note = self.vault / rule
        project_note.parent.mkdir(parents=True, exist_ok=True)
        project_note.write_text('Liman aktarım kodu PORTCONTROL.\n', encoding='utf-8')
        mapping = dict(folders={'projects/liman': 'liman', 'projects/park': 'park'}, shared_unscoped=True)
        (self.vault / '.beyin-projects.json').write_text(json.dumps(mapping), encoding='utf-8')
        self.cli('sync')
        for scope in ('global', 'liman'):
            self.cli('learn', '--candidate', 'İşaret ' + scope, '--scope', scope,
                     '--source', rule, '--session', 'project')
        self.submit('project', 'Öğrenilen: Aktarım kodu projeye özgüdür.', rule)
        pending = self.cli('learn', '--list', '--session', 'project')['candidates']
        self.assertEqual({row['scope'] for row in pending}, {'global', 'liman'})
        self.assertEqual(self.cli('learn', '--resolve', 'distilled', '--scope', 'liman',
                                  '--session', 'project')['resolved_count'], 1)
        self.assertEqual([row['scope'] for row in self.cli('learn', '--list')['candidates']], ['global'])

        # Opting out delivers nothing and cannot add a candidate or a note.
        before = snapshot(self.vault)
        ledger = self.state / 'learning-state.jsonl'
        raw = ledger.read_bytes()
        self.assertFalse(self.hook('transient', prompt='Haftalık rapor biçimi UNUSED_CANARY', no_memory=True))
        self.assertEqual(raw, ledger.read_bytes())
        self.assertEqual(snapshot(self.vault), before)
        # Different client and new interpreter. Current knowledge and local scope
        # must survive restart, while historical claims are not automatic evidence.
        fresh = self.hook('fresh', prompt='Haftalık rapor biçimi nedir?')
        self.assertIn('PDF', fresh)
        self.assertNotIn('CSV', fresh)
        self.assertNotIn('UNUSED_CANARY', fresh)
        for scope in ('liman', 'park'):
            rows = self.cli('context', 'Liman aktarım kodu', '--project', scope)['records']
            self.assertEqual(any(row['source'] == rule for row in rows), scope == 'liman')
        self.assertEqual(snapshot(self.vault), before)
