"""Learning journeys across sessions in a fresh installation, one process per command. Synthetic user decisions only.

The person supplies the preference, confirms the change and writes the concept.
This is not an evaluation of an agent's ability to infer those choices from chat.
"""
import hashlib
import json
from pathlib import Path
import unittest

from v3_package_helpers import (ScratchDirectory, install, isolated_env, patient_hook, run_python, snapshot,
                                 warm_installed_runtime)


class LearningJourneyTest(unittest.TestCase):
    def setUp(self):
        directory = ScratchDirectory(prefix='v3-learning-journey-')
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
        install(self.vault, self.state, self.env).check_returncode()
        warm_installed_runtime(self.vault)

    def cli(self, *args, request=None):
        call = run_python(self.vault / 'beyin.py', [*args, '--json'], self.vault, self.env, request)
        self.assertEqual(call.returncode, 0, (args[0], call.stderr[:180], call.stdout[:180]))
        return json.loads(call.stdout)

    def submit(self, ident, summary, *refs, session=None):
        options = [item for ref in refs for item in ('--ref', ref)]
        return self.cli('receipt', '--event-id', ident, '--session', session or ident, '--harness', 'claude',
                        '--summary', summary, *options)

    def hook(self, session, **kwargs):
        script = patient_hook(self.vault.parent, self.vault / '.claude/scripts/beyin_v3_hook.py')
        event = dict(hook_event_name='UserPromptSubmit', session_id=session,
                     event_id='turn-' + session, cwd=str(self.vault)) | kwargs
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

    def refused(self, reason, *args, request=None):
        call = run_python(self.vault / 'beyin.py', [*args, '--json'], self.vault, self.env, request)
        self.assertEqual(call.returncode, 1, (args[0], call.stdout[:180]))
        self.assertIn(reason, json.loads(call.stderr)['message'])

    def delivered(self, context):
        """The records a prompt hook hands over as current, without the notices around them."""
        self.assertIn('{"records"', context)
        value, _ = json.JSONDecoder().raw_decode(context, context.index('{"records"'))
        return {row['source']: row['text'] for row in value['records']}

    def authored(self):
        """Markdown sources a person or an agent wrote; receipts and their generated views are not notes."""
        return [name for name in snapshot(self.vault) if name.endswith('.md')
                and name.startswith(('knowledge/', 'notes/', 'projects/')) and not name.startswith('knowledge/v3/')]

    def holding(self, token):
        """Every vault or state file whose raw bytes contain the token, SQLite files included."""
        return [path.relative_to(root.parent).as_posix() for root in (self.vault, self.state)
                for path in sorted(root.rglob('*')) if path.is_file() and token.encode() in path.read_bytes()]

    def test_same_note_replacement_project_rule_and_nosave_after_five_sessions(self):
        # The test above edits one concept in place and opts out with the client's no_memory flag.
        # Here the change is a second note, the opt-out is the tag a person types, and the two
        # optional features that keep words from a chat are on, so there is something to leak.
        self.cli('preferences', '--session-goal', 'on')
        self.cli('chat-trace', 'on')
        old, new = 'knowledge/concepts/rapor-bicimi.md', 'knowledge/concepts/rapor-bicimi-yeni.md'
        rule = 'projects/liman/Kurallar.md'
        self.assertEqual(self.authored(), [])

        # 1: a preference becomes one note. The stored goal proves that the byte scan sees a prompt.
        self.hook('one', prompt='Haftalık rapor biçimi CSV olsun OPEN_CANARY')
        self.assertTrue(self.holding('OPEN_CANARY'))
        self.cli('note-create', request=dict(source=old, text='Haftalık rapor biçimi CSV.',
                                             metadata=dict(id='rapor-csv', kind='preference')))
        self.submit('one', 'Tercih kaydedildi.\nÖğrenilen: Haftalık rapor biçimi CSV.', old)

        # 2: the same preference again. The prompt already brings the note, a second one under its
        # path or id is refused, and the targeted edit leaves the count at one.
        self.assertIn(old, self.delivered(self.hook('two', prompt='Haftalık rapor biçimi yine CSV olsun')))
        again = dict(text='Haftalık rapor biçimi CSV.', metadata=dict(id='rapor-csv'))
        self.refused('source exists', 'note-create', request=dict(again, source=old))
        self.refused('record id already in use', 'note-create',
                     request=dict(again, source='knowledge/concepts/baska.md'))
        self.cli('note-edit', '--file', '-', request=dict(
            source=old, expected_sha256=self.cli('note-read', old)['sha256'],
            edits=[dict(old='CSV.', new='CSV. İkinci oturumda yinelendi.')]))
        self.assertEqual(self.authored(), [old])

        # 3: the preference changes. A new note names the one it replaces; the old source stays.
        self.hook('three', prompt='Haftalık rapor biçimi artık PDF olsun')
        retired = (self.vault / old).read_bytes()
        self.cli('note-create', request=dict(source=new, text='Haftalık rapor biçimi PDF.', metadata=dict(
            id='rapor-pdf', kind='preference', supersedes=['rapor-csv'])))

        # 4: a rule for one of two projects.
        for name in ('liman', 'park'):
            (self.vault / 'projects' / name).mkdir(parents=True, exist_ok=True)
        mapping = dict(folders={'projects/liman': 'liman', 'projects/park': 'park'}, shared_unscoped=True)
        (self.vault / '.beyin-projects.json').write_text(json.dumps(mapping), encoding='utf-8')
        self.hook('four', prompt='Bu projede aktarım kodu PORTCONTROL olsun', cwd=str(self.vault / 'projects/liman'))
        self.cli('note-create', request=dict(source=rule, text='# Kurallar\n\n- Aktarım kodu PORTCONTROL olsun.',
                                             metadata={}))
        before = snapshot(self.vault)

        # 5: [NoSave] once, in mixed case, covers the later untagged turn and an explicit chat trace
        # of this session.
        self.hook('five', prompt='[NoSave] Haftalık rapor biçimi XLSX SECRET_CANARY')
        self.hook('five', event_id='five-later', prompt='Haftalık rapor alıcısı SECRET_CANARY')
        self.refused('[kaydetme]', 'chat-trace', 'write', '--harness', 'codex', '--session',
                     hashlib.sha256(b'five').hexdigest()[:24], '--text', 'SECRET_CANARY')

        # 6: new sessions, each command its own interpreter. The replacement is the only current
        # answer; the first receipt may still say CSV, but only below its historical label.
        fresh = self.hook('six', prompt='Haftalık rapor biçimi nedir?')
        current = self.delivered(fresh)
        self.assertIn('PDF', current.get(new, ''))
        self.assertNotIn(old, current)
        self.assertNotIn('CSV', fresh.split('historical agent claim')[0])
        listed = [row['source'] for row in self.cli('context', 'Haftalık rapor biçimi')['records']]
        self.assertIn(new, listed)
        self.assertNotIn(old, listed)
        self.assertEqual((self.vault / old).read_bytes(), retired)
        # The working directory alone brings the project's rule, and only that project's.
        for folder, expected in (('projects/liman', True), ('projects/park', False), ('', False)):
            with self.subTest(folder=folder or 'vault root'):
                opening = self.hook('open-' + (folder or 'root'), hook_event_name='SessionStart',
                                    cwd=str(self.vault / folder))
                self.assertEqual('PORTCONTROL' in opening, expected)
        self.assertEqual(self.authored(), sorted([old, new, rule]))
        self.assertEqual(self.holding('SECRET_CANARY'), [])
        self.assertEqual(snapshot(self.vault), before)
