"""Learning journeys across sessions, every command with fresh modules. Synthetic user decisions only.

The person supplies the preference, confirms the change and writes the concept.
This is not an evaluation of an agent's ability to infer those choices from chat.
"""
import json
import unittest

from v3_in_process import run_here
from v3_learning_test import LearningCase, session_key
from v3_package_helpers import patient_hook, run_python, snapshot


class LearningJourneyTest(LearningCase):
    installed = True
    started = set()

    def run_as_client(self, name, script, args, request=None):
        """The first use of a command or hook event in this module is a process of its own, as a client starts it."""
        run = run_here if name in self.started else run_python
        self.started.add(name)
        return run(script, args, self.vault, self.env, request)

    def cli(self, *args, request=None):
        call = self.run_as_client(args[0], self.vault / 'beyin.py', args, request)
        self.assertEqual(call.returncode, 0, (args[0], call.stderr[:180], call.stdout[:180]))
        return json.loads(call.stdout)

    def submit(self, ident, summary, *refs, session=None):
        options = [item for ref in refs for item in ('--ref', ref)]
        return self.cli('receipt', '--event-id', ident, '--session', session or ident, '--harness', 'claude',
                        '--summary', summary, *options)

    def hook(self, session, **kwargs):
        script = patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py')
        event = dict(hook_event_name='UserPromptSubmit', session_id=session,
                     event_id='turn-' + session, cwd=str(self.vault)) | kwargs
        call = self.run_as_client(event['hook_event_name'], script,
                                  ['--vault', self.vault, '--state', self.state, '--harness', 'codex'], event)
        self.assertEqual(call.returncode, 0, call.stderr)
        self.assertFalse((self.state / 'hook-error.json').exists())
        return json.loads(call.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

    def map_projects(self):
        mapping = dict(folders={'projects/liman': 'liman', 'projects/park': 'park'}, shared_unscoped=True)
        (self.vault / '.beyin-projects.json').write_text(json.dumps(mapping), encoding='utf-8')

    def test_repeat_correction_project_opt_out_and_fresh_recall(self):
        # Two wordings, deliberately recorded with the same declaration. Different
        # wording without that common label is not a machine-confirmed equivalence.
        evidence = 'notes/brief.md'
        self.note(evidence, 'Rapor biçimi için görüşme notu.')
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
        prefix = '---\nid: digest-format\nkind: preference\n---\nHaftalık rapor biçimi '
        target = self.note(concept, prefix + 'CSV.')
        self.submit('distil', lesson, evidence, concept, session='again')
        self.assertEqual(self.cli('learn', '--review')['pending'], 0)
        self.note(concept, prefix + 'PDF.')
        self.submit('correction', 'Öğrenilen: Haftalık rapor biçimi PDF.', evidence, concept)
        self.assertEqual(self.cli('learn', '--review')['pending'], 0)
        self.assertEqual(list(target.parent.glob('digest*.md')), [target])

        # One shared evidence path must not let the receipt decide two scopes.
        rule = 'projects/liman/export.md'
        self.note(rule, 'Liman aktarım kodu PORTCONTROL.')
        self.map_projects()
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
        raw = self.ledger.read_bytes()
        self.assertFalse(self.hook('transient', prompt='Haftalık rapor biçimi UNUSED_CANARY', no_memory=True))
        self.assertEqual(raw, self.ledger.read_bytes())
        self.assertEqual(snapshot(self.vault), before)
        # Different client. Current knowledge and local scope must survive,
        # while historical claims are not automatic evidence.
        fresh = self.hook('fresh', prompt='Haftalık rapor biçimi nedir?')
        self.assertIn('PDF', fresh)
        self.assertNotIn('CSV', fresh)
        self.assertNotIn('UNUSED_CANARY', fresh)
        for scope in ('liman', 'park'):
            rows = self.cli('context', 'Liman aktarım kodu', '--project', scope)['records']
            self.assertEqual(any(row['source'] == rule for row in rows), scope == 'liman')
        self.assertEqual(snapshot(self.vault), before)

    def refused(self, reason, *args, request=None):
        call = run_here(self.vault / 'beyin.py', args, self.vault, self.env, request)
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
        self.assertEqual(self.authored(), ['notes/a.md', 'notes/b.md'])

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
        self.assertEqual(self.authored(), [old, 'notes/a.md', 'notes/b.md'])

        # 3: the preference changes. A new note names the one it replaces; the old source stays.
        self.hook('three', prompt='Haftalık rapor biçimi artık PDF olsun')
        retired = (self.vault / old).read_bytes()
        self.cli('note-create', request=dict(source=new, text='Haftalık rapor biçimi PDF.', metadata=dict(
            id='rapor-pdf', kind='preference', supersedes=['rapor-csv'])))

        # 4: a rule for one of two projects.
        for name in ('liman', 'park'):
            (self.vault / 'projects' / name).mkdir(parents=True, exist_ok=True)
        self.map_projects()
        self.hook('four', prompt='Bu projede aktarım kodu PORTCONTROL olsun', cwd=str(self.vault / 'projects/liman'))
        self.cli('note-create', request=dict(source=rule, text='# Kurallar\n\n- Aktarım kodu PORTCONTROL olsun.',
                                             metadata={}))
        before = snapshot(self.vault)

        # 5: [NoSave] once, in mixed case, covers the later untagged turn and an explicit chat trace
        # of this session.
        self.hook('five', prompt='[NoSave] Haftalık rapor biçimi XLSX SECRET_CANARY')
        self.hook('five', event_id='five-later', prompt='Haftalık rapor alıcısı SECRET_CANARY')
        self.refused('[kaydetme]', 'chat-trace', 'write', '--harness', 'codex', '--session',
                     session_key('five'), '--text', 'SECRET_CANARY')

        # 6: new sessions. The replacement is the only current answer; the first receipt may
        # still say CSV, but only below its historical label.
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
        self.assertEqual(self.authored(), sorted([old, new, rule, 'notes/a.md', 'notes/b.md']))
        self.assertEqual(self.holding('SECRET_CANARY'), [])
        self.assertEqual(snapshot(self.vault), before)


class FiveSessionsTest(LearningCase):
    """RFC #368 P0-A definition of done: five sessions, then an accurate recall in a fresh sixth one."""

    # note, its text, the lesson staged from it, its scope
    SESSIONS = (
        ('knowledge/architecture.md',
         '---\nkind: knowledge\ntitle: Architecture Decisions\n---\n\n# Architecture Decisions\n\n'
         '- Storage: SQLite WAL mode with synchronous=NORMAL is mandated for high concurrency.\n'
         '- Initial Timeout: 5 seconds timeout for lock acquisition.',
         'SQLite WAL mode with synchronous=NORMAL is mandated for high concurrency', 'global'),
        ('🔮 850-Companion/Kurallar.md',
         '# Kurallar ve Çalışma Prensipleri\n\n'
         '- **kural:** Public API fonksiyonlarında daima açık keyword arguments ve tip doğrulaması kullan.',
         'Public API fonksiyonlarında daima açık keyword arguments ve tip doğrulaması kullan', 'global'),
        # The person corrects the first decision.
        ('knowledge/architecture.md',
         '---\nkind: knowledge\ntitle: Architecture Decisions\n---\n\n# Architecture Decisions\n\n'
         '- Storage: SQLite WAL mode with synchronous=NORMAL is mandated for high concurrency.\n'
         '- Corrected Timeout: Lock acquisition timeout increased to 15 seconds on Windows network shares '
         '(supersedes 5s).',
         'Lock acquisition timeout increased to 15 seconds on Windows network shares (supersedes 5s)', 'global'),
        ('projects/sentinel/Kurallar.md',
         '# Sentinel Proje Kuralları\n\n'
         '- [scope: sentinel] Tüm telemetri uyarıları 60 saniye içinde tekilleştirilmelidir (deduplicated).',
         'Sentinel projesinde tüm telemetri uyarıları 60 saniye içinde tekilleştirilmelidir', 'sentinel'),
        ('tasks/db-migration.md',
         '---\nid: task-db-migration\nstatus: done\nrevision: 2\n---\n\n# Database Connection Pool Migration\n\n'
         'Status: done. Zero downtime verified on test cluster.',
         'Database connection pool migration completed with zero downtime', 'global'))

    def test_a_fresh_sixth_session_recalls_five_sessions(self):
        for number, (source, text, lesson, scope) in enumerate(self.SESSIONS):
            session = session_key(f'session-{number}')
            self.note(source, text)
            self.stage(session, lesson, source, scope=scope)
            self.engine.sync()
            done = self.receipt(f'rcpt-{number}', 'Finished.\nÖğrenilen: ' + lesson, source, session=session)
            self.assertEqual((done['status'], done.get('candidates_resolved')), ('succeeded', 1))
        (self.vault / '.beyin-projects.json').write_text(json.dumps({
            'folders': {'projects/sentinel': 'sentinel'}, 'shared_unscoped': True}), encoding='utf-8')
        self.note('notes/private-canary.md',
                  '---\nvisibility: private\n---\n# PRIVATE_LIFECYCLE_CANARY SQLite WAL telemetri')
        self.engine.sync()

        def recall(query, source, *options):
            """What the source says in the answer; None when the answer leaves it out."""
            answer = self.cli('context', query, '--harness', 'codex', *options)
            self.assertNotIn('PRIVATE_LIFECYCLE_CANARY', json.dumps(answer))
            return next((row['text'] for row in answer['records'] if row['source'] == source), None)

        architecture, preference, _, rule, task = [source for source, *_ in self.SESSIONS]
        self.assertIn('SQLite WAL mode with synchronous=NORMAL', recall('SQLite WAL mode synchronous', architecture))
        self.assertIn('keyword arguments', recall('keyword arguments tip doğrulaması', preference))
        corrected = recall('timeout Windows network shares', architecture)
        self.assertIn('15 seconds on Windows network shares', corrected)
        self.assertNotIn('Initial Timeout: 5 seconds', corrected)
        query = 'telemetri uyarıları tekilleştirilmelidir'
        self.assertIn('60 saniye', recall(query, rule, '--project', 'sentinel'))
        self.assertIsNone(recall(query, rule, '--project', 'unrelated'))
        self.assertIn('done', recall('task-db-migration Connection Pool', task).lower())
        self.assertEqual((len(self.texts(status='distilled')), self.texts(status='candidate')), (5, []))


if __name__ == '__main__':
    unittest.main()
