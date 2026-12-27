"""note-create, and the names and folders where note-create, task-create and note-edit may open a new file."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_v3_companion as companion
import beyin_v3_index as index_settings
import beyin_v3_projects as projects
from beyin_v3_source_paths import EXCLUDED_FILES
from beyin_v3_sync import SyncEngine, parse
import beyin_v3_workspaces as workspaces
from v3_in_process import as_text, run_here
from v3_package_helpers import ScratchDirectory, inherited_env, install, isolated_env, run_python

SPEC = importlib.util.spec_from_file_location('note_create_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)

TEXT = 'Synthetic calibration rule.\n'
# Names a supported client loads as trusted project instructions, in any letter case.
CLIENT_FILES = ('CLAUDE.md', 'CLAUDE.local.md', 'AGENTS.override.md', 'claude.LOCAL.md', 'Agents.Override.MD')


def nfd(text):
    return unicodedata.normalize('NFD', text)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='beyin-note-create-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        environment = patch.dict(os.environ, BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1')
        environment.start()
        self.addCleanup(environment.stop)
        for name in ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'PI_SESSION_ID'):
            os.environ.pop(name, None)

    def assert_no_journal(self):
        self.assertEqual(list((self.state / 'markdown-journal').glob('*')), [])

    def indexed_record(self, source):
        with self.engine.store._connect() as db:
            row = db.execute(
                'SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id WHERE m.source=?',
                (source,),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def create(self, source, text=TEXT, **metadata):
        """note_create that must write and index exactly this source; returns the indexed record."""
        result = self.engine.note_create(source, text, metadata)
        self.assertEqual((result['status'], result['source']), ('succeeded', source))
        self.assertTrue((self.vault / source).is_file())
        record = self.indexed_record(source)
        self.assertEqual(record['source'], source)
        return record

    def assert_not_created(self, source, message=''):
        with self.assertRaisesRegex(ValueError, message) as caught:
            self.engine.note_create(source, 'Refused body.\n', {})
        self.assertFalse((self.vault / source).exists())
        self.assert_no_journal()
        return str(caught.exception)

    def invoke(self, command, payload, *args):
        """(result, exit code) of one command in this process."""
        argv = ['--vault', str(self.vault), '--state', str(self.state), command, *args]
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))):
            return cli.main(argv, return_result=True)

    def request(self, command, source, text=TEXT):
        if command == 'note-edit':
            return {'source': source, 'expected_sha256': None, 'content': text}
        metadata = {'id': 'synthetic-' + hashlib.sha256(source.encode()).hexdigest()[:12]}
        if command == 'task-create':
            metadata.update(owner='Synthetic Reviewer', status='active')
        return {'source': source, 'text': text, 'metadata': metadata}

    def written(self, command, source, text=TEXT):
        result, code = self.invoke(command, self.request(command, source, text))
        self.assertEqual((code, result['source']), (0, source), result)
        self.assertIn(text, (self.vault / source).read_text(encoding='utf-8'))

    def files(self):
        return sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*')
                      if '.beyin-note-write' not in path.parts)

    def refused(self, command, source, message, exists=False):
        """Refused before the journal: nothing is left that a later sync would finish or report."""
        before = self.files()
        result, code = self.invoke(command, self.request(command, source))
        self.assertEqual((code, result['error']), (1, 'ValueError'), result)
        self.assertIn(message, result['message'])
        self.assert_no_journal()
        # macOS opens an existing file under its other Unicode form, and Windows can answer for a
        # device name; the listing proves nothing was created there either.
        if not exists and not (os.name == 'nt' and 'device' in message):
            self.assertFalse(os.path.lexists(self.vault / source))  # an over-long name makes Path.exists raise on 3.11
        self.assertEqual(self.files(), before)


class RequestTest(Base):
    def test_content_is_an_alias_of_text(self):
        for index, body in enumerate(({'content': 'Same body.'}, {'text': 'Same body.', 'content': 'Same body.'},
                                      {'text': 'Same body.', 'content': None})):
            with self.subTest(body=body):
                source = f'notes/{index}.md'
                result, code = self.invoke('note-create', {'source': source, 'metadata': {'id': f'n{index}'}, **body})
                self.assertEqual((code, result['status']), (0, 'succeeded'), result)
                metadata, text = parse((self.vault / source).read_text(encoding='utf-8'))
                self.assertEqual((metadata['id'], text), (f'n{index}', 'Same body.\n'))

        keyed = {'source': 'notes/keyed.md', 'idempotency_key': 'alias-create-1'}
        self.assertEqual(self.invoke('note-create', {**keyed, 'content': 'Stable body.'})[1], 0)
        retry, code = self.invoke('note-create', {**keyed, 'text': 'Stable body.'})
        self.assertEqual((code, retry.get('idempotent')), (0, True), retry)
        conflict, code = self.invoke('note-create', {**keyed, 'text': 'Different body.'})
        self.assertEqual((code, conflict['error']), (1, 'ValueError'))
        self.assertIn('different request', conflict['message'])

    def test_missing_conflicting_or_malformed_fields_return_value_error(self):
        for payload, message in (
                ([], 'JSON object'),
                ('not-a-dict', 'JSON object'),
                (None, 'JSON object'),
                ({}, 'source'),
                ({'text': 'hello'}, 'source'),
                ({'source': '', 'text': 'hello'}, 'source'),
                ({'source': 123, 'text': 'hello'}, 'source'),
                ({'source': 'notes/a.md'}, 'text'),
                ({'source': 'notes/a.md', 'text': None, 'content': None}, "'text' (or 'content')"),
                ({'source': 'notes/a.md', 'text': ''}, 'text'),
                ({'source': 'notes/a.md', 'content': '   '}, 'text'),
                ({'source': 'notes/a.md', 'content': 42}, 'text'),
                ({'source': 'notes/a.md', 'text': 'one', 'content': 'two'}, 'not both with different values'),
                ({'source': 'notes/a.md', 'text': 1, 'content': True}, 'not both with different values'),
                ({'source': 'notes/a.md', 'text': 'ok', 'metadata': ['bad']}, 'metadata')):
            with self.subTest(payload=payload):
                result, code = self.invoke('note-create', payload)
                self.assertEqual((code, result['error']), (1, 'ValueError'), result)
                self.assertIn(message, result['message'])
        result, code = self.invoke('note-create', {'source': 'notes/a.md', 'content': 'bad \ud800 text'})
        self.assertEqual((code, result['error']), (1, 'Utf8InputError'))
        self.assertFalse((self.vault / 'notes/a.md').exists())

    def test_command_answers_on_stdout_and_names_note_edit_on_stderr(self):
        (self.vault / 'projects').mkdir()
        for run, source, code in ((run_python, 'projects/kitchen/Kurallar.md', 0),
                                  (run_python, 'daily/2026-11-28.md', 1),
                                  (run_here, 'notes/missing-body.md', 1)):
            with self.subTest(source=source):
                payload = {'source': source, 'text': TEXT, 'metadata': {}}
                if 'missing' in source:
                    del payload['text']
                done = as_text(run(ROOT / 'scripts/beyin_v3.py', [
                    '--vault', self.vault, '--state', self.state, '--json', 'note-create', '--file', '-'], ROOT,
                    inherited_env(BEYIN_UPDATES_OFF='1', PYTHONIOENCODING='utf-8'), payload))
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
                self.assertNotIn('Traceback', done.stderr)
                answer = json.loads(done.stderr if code else done.stdout)
                if code:
                    self.assertEqual(answer['error'], 'ValueError')
                else:
                    self.assertEqual((answer['status'], answer['source']), ('succeeded', source))
                if source.startswith('daily'):
                    self.assertIn('note-edit', answer['message'])
                    self.assertIn('expected_sha256: null', answer['message'])


class PortableNameTest(Base):
    """A name that another system cannot store is refused before the durable journal is written."""

    def test_names_windows_cannot_store_are_refused(self):
        stream, dots, device = 'Windows cannot store (:)', 'ends with a dot or space', 'reserved Windows device name'
        letters = 'characters Windows cannot store'
        path = 'device paths are not sources'
        for command, folder, names, message in (
                ('note-create', 'knowledge/', ('a.md:akis.md',), stream),
                ('note-create', 'knowledge/', ('CON.md', 'nul.md', 'COM1.md', 'LPT9.md', 'AUX/note.md', 'COM0.md',
                                               'lpt0.md', 'Con.tar.md', 'prn'), device),
                ('note-create', 'knowledge/', ('CONIN$.md', 'CONOUT$.md', 'COM\u00b9.md', 'LPT\u00b2.md',
                                               'con .md'), path),
                ('note-create', 'knowledge/', ('nokta.', 'nokta./note.md', 'bosluk /note.md', 'not.md '), dots),
                ('note-create', 'knowledge/', ('a<b.md', 'a>b.md', 'a"b.md', 'a|b.md', 'a?b.md', 'a*b.md',
                                               'no\x01te.md', 'sek\tme.md', 'alt/sat\nir.md'), letters),
                ('note-create', 'knowledge/', ('geri\\bolu.md',),
                 'use a vault-relative Markdown path with / separators'),
                ('task-create', 'tasks/', ('a.md:akis.md',), stream),
                ('task-create', 'tasks/', ('CON.md', 'NUL.md'), path),
                ('task-create', 'tasks/', ('nokta./task.md', 'bosluk /task.md'), dots),
                ('task-create', 'tasks/', ('a?b.md',), 'Windows cannot store (?)'),
                ('note-edit', 'notes/', ('Yeni?.md',), 'Windows cannot store (?)'),
                # 128 two-byte letters: 259 UTF-8 bytes with the extension, over ext4's 255-byte name limit.
                ('note-create', 'knowledge/', ('\u015f' * 128 + '.md', 'a' * 300 + '.md', '\u00e7' * 130 + '/not.md'),
                 'at most 255'),
                ('note-create', 'knowledge/', ('/'.join(['\u00e7' * 100] * 3) + '/not.md',),
                 'a new source may be at most 512'),
                ('task-create', 'tasks/', ('b' * 300 + '.md',), 'at most 255')):
            for name in names:
                with self.subTest(command=command, name=name):
                    self.refused(command, folder + name, message)
        # A name refused after journaling left every later sync in conflict.
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def test_names_near_the_rules_are_still_created(self):
        limit = '\u015f' * 126 + '.md'
        self.assertEqual(len(limit.encode('utf-8')), 255)
        for name in ('CONSOLE.md', 'COM10.md', 'lpt.md', 'auxiliary.md', 'nokta..md', '\U0001F3AF Hedef notu.md',
                     'Arşiv/Müşteri Şifre notu.md', 'İŞ-ığüşöç.md', limit):
            with self.subTest(name=name):
                self.written('note-create', 'knowledge/' + name)
        self.written('task-create', 'tasks/Görev-çığ.md')
        self.written('note-edit', 'notes/Yeni-çığ.md')

    @unittest.skipIf(os.name == 'nt', 'These names cannot be created on Windows.')
    def test_existing_notes_with_portable_punctuation_still_read_and_edit(self):
        # Legal on macOS and Linux, and sync already indexes them.
        (self.vault / 'knowledge').mkdir()
        for name in ('Neden?.md', 'A|B.md', '"Alıntı".md'):
            with self.subTest(name=name):
                source, path = 'knowledge/' + name, self.vault / 'knowledge' / name
                path.write_bytes('Ad duruyor.\n'.encode())
                read, code = self.invoke('note-read', None, source)
                self.assertEqual((code, read['source'], read['content']), (0, source, 'Ad duruyor.\n'))
                edited, code = self.invoke('note-edit', {'source': source, 'expected_sha256': read['sha256'],
                                                         'edits': [{'old': 'duruyor', 'new': 'güncellendi'}]})
                self.assertEqual((code, edited['status']), (0, 'written'))
                self.assertEqual(path.read_text(encoding='utf-8'), 'Ad güncellendi.\n')

    def test_another_unicode_form_of_an_existing_name_is_never_added(self):
        folder, tasks = 'knowledge/\u00c7al\u0131\u015fma', 'tasks/\u00c7al\u0131\u015fma'
        note = 'knowledge/\u00d6zet.md'
        for name in (folder, tasks):
            (self.vault / name).mkdir(parents=True)
        (self.vault / folder / 'var.md').write_bytes('Var olan not.\n'.encode('utf-8'))
        (self.vault / note).write_bytes('Var olan ozet.\n'.encode('utf-8'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertNotEqual(nfd(folder), folder)
        for command, source, existing in (('note-create', nfd(folder) + '/yeni.md', folder),
                                          ('note-create', nfd(note), note),
                                          ('task-create', nfd(tasks + '/g\u00f6rev.md'), tasks)):
            with self.subTest(source=source):
                self.refused(command, source, repr(existing) + ' already exists in another Unicode form', exists=True)
        self.assertEqual((self.vault / note).read_bytes(), 'Var olan ozet.\n'.encode('utf-8'))

        source = nfd(folder) + '/yeni.md'
        result, code = self.invoke('note-edit', self.request('note-edit', source))
        if os.path.lexists(self.vault / nfd(folder)):
            # macOS opens the existing folder for either form; note-edit writes under its stored spelling.
            self.assertEqual((code, result['source']), (0, folder + '/yeni.md'), result)
        else:
            self.assertEqual((code, result['error']), (1, 'ValueError'))
            self.assertIn('already exists in another Unicode form', result['message'])
        # One folder and one note per name remain, whatever the volume does with Unicode forms.
        self.assertEqual(len(list((self.vault / 'knowledge').iterdir())), 2)
        self.assert_no_journal()
        self.assertEqual(self.engine.sync()['status'], 'succeeded')


class InstalledTest(unittest.TestCase):
    def test_installed_commands_create_edit_index_and_refuse(self):
        scratch = ScratchDirectory(prefix='beyin-note-create-')
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name).resolve()
        vault, state, env = root / 'vault', root / 'state', isolated_env(root / 'home')
        vault.mkdir()
        installed = install(vault, state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

        def beyin(*args, payload=None, run=run_python, code=0):
            done = as_text(run(vault / 'beyin.py', [*args, '--json'], vault, env, payload))
            self.assertEqual(done.returncode, code, done.stdout + done.stderr)
            return json.loads(done.stderr if code else done.stdout)
        source = 'knowledge/İş-çığ.md'
        self.assertEqual(beyin('note-create', payload={'source': source, 'text': TEXT})['source'], source)
        raw = (vault / source).read_bytes()
        edited = beyin('note-edit', '--file', '-', run=run_here, payload={
            'source': source, 'expected_sha256': hashlib.sha256(raw).hexdigest(),
            'edits': [{'old': 'calibration rule', 'new': 'calibration updated'}]})
        self.assertEqual(edited['status'], 'written')
        self.assertIn(b'calibration updated', (vault / source).read_bytes())
        task = {'source': 'tasks/a.md:akis.md', 'text': TEXT, 'metadata': {'id': 'a', 'owner': 'a', 'status': 'active'}}
        self.assertIn('Windows cannot store (:)', beyin('task-create', payload=task, code=1)['message'])
        self.assertEqual(list((state / 'markdown-journal').glob('*')), [])
        self.assertEqual(beyin('sync')['status'], 'succeeded')
        self.assertIn(source, json.dumps(beyin('context', 'Synthetic calibration'), ensure_ascii=False))


class InstructionFileTest(Base):
    """Agent instruction files are never note writes: a client would load them as trusted instructions."""
    REFUSAL = 'configuration or excluded source rejected'

    def test_no_writer_creates_a_client_instruction_file(self):
        # note-create and task-create refuse a suffix other than lowercase .md before this check.
        lower = [name for name in CLIENT_FILES if name.endswith('.md')]
        for name in CLIENT_FILES:
            self.assertIn(name.casefold(), EXCLUDED_FILES)
        for command, sources, ordinary in (
                ('note-edit', [folder + name for name in CLIENT_FILES for folder in ('', 'notes/')],
                 ['notes/local.md']),
                ('note-create', ['notes/sub/' + name for name in lower], ['notes/sub/override.md']),
                ('task-create', [folder + name for name in lower for folder in ('tasks/', 'tasks/sub/')]
                 + ['tasks/setup-notes.md', 'tasks/node_modules/plan.md'],
                 ['tasks/override.md', 'tasks/sub/local.md'])):
            for source in sources:
                with self.subTest(command=command, source=source):
                    self.refused(command, source, self.REFUSAL)
            for source in ordinary:
                self.written(command, source)

    def test_moc_refuses_client_instruction_file_names(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/a.md').write_text('# A\n', encoding='utf-8')
        for name in CLIENT_FILES:
            with self.subTest(name=name):
                result, code = self.invoke('moc', None, '--folder', 'knowledge', '--file', name)
                self.assertNotEqual(code, 0, result)
                self.assertIn('reserved for instruction', json.dumps(result))
                self.assertFalse(os.path.lexists(self.vault / 'knowledge' / name))

    def test_sync_does_not_index_client_instruction_files(self):
        for source in ('CLAUDE.local.md', 'AGENTS.override.md', 'notes/CLAUDE.local.md', 'notes/plain.md'):
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(TEXT, encoding='utf-8')
        self.engine.sync(full=True)
        with self.engine.store._connect() as db:
            indexed = sorted(row[0] for row in db.execute('SELECT source FROM markdown_sources'))
        self.assertEqual(indexed, ['notes/plain.md'])


class FolderTest(Base):
    """note-create writes below notes/, knowledge/, a project folder, and what a workspace registered."""

    def test_notes_knowledge_and_project_folders_are_allowed(self):
        for name in ('projects', '🏰 300-Projects', '300-Projects', 'Projeler', '🚀 200-Projeler'):
            (self.vault / name).mkdir()
        for source in ('notes/plain.md', 'notes/sub/item.md', 'knowledge/concept.md', 'knowledge/sub/item.md',
                       'projects/kitchen/Kurallar.md', '🏰 300-Projects/kitchen/Kurallar.md',
                       '🏰 300-Projects/kitchen/specs/checklist.md', '300-Projects/kitchen/Kurallar.md',
                       'Projeler/kitchen/Kurallar.md', '🚀 200-Projeler/kitchen/Kurallar.md'):
            with self.subTest(source=source):
                record = self.create(source, 'Keep counters clear.\n', project='kitchen', kind='rule')
                self.assertEqual(record['project'], 'kitchen')
                self.assertIn('Keep counters clear.', record['text'])
        with self.assertRaisesRegex(ValueError, 'source exists'):
            self.engine.note_create('projects/kitchen/Kurallar.md', 'Overwrite attempt.\n', {})
        # A project-like folder name that does not exist in the vault is rejected.
        self.assert_not_created('ghost-projects/kitchen/Kurallar.md', 'note-edit')
        self.assertFalse((self.vault / 'ghost-projects').exists())
        self.assert_no_journal()

    def test_note_create_project_kurallar_is_delivered_by_companion_context(self):
        folder = self.vault / companion.DEFAULT_DIRECTORY
        folder.mkdir(parents=True)
        for name, text in (('Core.md', '# Core\nIdentity.\n'), ('Kurallar.md', '# Kurallar\n- Global rule.\n'),
                           ('Last-Session.md', '## 2026-11-28 09:00 · init · abcd1234\nInit.\n'),
                           ('Threads.md', '## Active Threads\n'), ('Journal.md', '# Journal\n')):
            (folder / name).write_text(text, encoding='utf-8')
        (self.vault / 'projects').mkdir()
        self.create('projects/kitchen/Kurallar.md', '# Kitchen Rules\n- Kitchen specific rule marker.\n')
        context = companion.context(self.engine.store, 8000, 'session-1', 'claude', project='kitchen')
        self.assertIn('[projects/kitchen/Kurallar.md]', context)
        self.assertIn('Kitchen specific rule marker.', context)

    def test_registered_workspace_folders_are_allowed_up_to_their_boundary(self):
        for name in ('areas/kitchen', 'team'):
            (self.vault / name).mkdir(parents=True)
        workspaces.create_workspace(self.vault, 'kitchen', sources=['areas/kitchen'])
        workspaces.create_workspace(self.vault, 'team-ws', sources=['team'])
        workspaces.create_workspace(self.vault, 'gamma', note_roots=['custom-notes/gamma'],
                                    rules_file='custom-rules/gamma/Kurallar.md')
        for source in ('areas/kitchen/Kurallar.md', 'areas/kitchen/sub/design.md', 'team/Kurallar.md',
                       'custom-notes/gamma/finding.md', 'custom-rules/gamma/Kurallar.md'):
            with self.subTest(source=source):
                self.create(source)
        for outside in ('areas/kitchen-extra/Kurallar.md', 'areas/kitchen.md', 'custom-rules/gamma/other.md'):
            with self.subTest(outside=outside):
                self.assert_not_created(outside, 'note-edit')

    def test_managed_human_hidden_and_unsafe_paths_are_rejected(self):
        for source in ('tasks/t.md', 'TASKS/t.md', 'receipts/r.md', 'RECEIPTS/r.md', 'daily/v3/2026-11-28.md',
                       'knowledge/v3/outcomes.md'):
            with self.subTest(managed=source):
                self.assertNotIn('note-edit', self.assert_not_created(source, 'new semantic notes belong under'))
        for source in ('daily/2026-11-28.md', 'raw/clip.md', 'readme.md', 'projects/bare.md',
                       '🏰 300-Projects/bare.md', '300-Projects/bare.md', 'other/note.md',
                       '🔮 850-Companion/Last-Session.md'):
            with self.subTest(human=source):
                message = self.assert_not_created(source, 'new semantic notes belong under')
                self.assertIn('note-edit', message)
                self.assertIn('expected_sha256: null', message)
        for source in ('notes/plain.txt', 'projects/kitchen/Kurallar.txt', '.agents/skills/foo.md', '.claude/note.md',
                       'projects/.hidden/Kurallar.md', 'projects/kitchen/.secret.md', '../escape.md',
                       'projects/../escape.md', 'projects/kitchen/../../escape.md'):
            with self.subTest(unsafe=source):
                self.assert_not_created(source)
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_sensitive_and_excluded_folders_are_rejected_also_under_projects_or_workspaces(self):
        (self.vault / '🔐 Kasa').mkdir()
        (self.vault / projects.PROJECT_SCOPES_FILE).write_text(
            json.dumps({'folders': {'🔐 Kasa': 'kasa'}, 'shared_unscoped': False}), encoding='utf-8')
        for source in ('🔐 Kasa/secret.md', 'projects/🔐 Kasa/Kurallar.md', 'projects/kitchen/🔐 Kasa/secret.md',
                       'projects/kitchen/Private/secret.md', 'projects/kitchen/MÜŞTERİLER/client.md'):
            with self.subTest(sensitive=source):
                self.assert_not_created(source, 'sensitive directory')
        index_settings.save(self.state, self.vault, add=['Arşiv'])
        self.assert_not_created('projects/kitchen/arşiv/old.md', 'excluded from the index')
        index_settings.save(self.state, self.vault, add=['projects'])
        self.assert_not_created('projects/kitchen/Kurallar.md', 'excluded from the index')
        index_settings.save(self.state, self.vault, remove=['projects'])
        for name in ('AGENTS.md', 'CLAUDE.md', 'setup-custom.md', 'node_modules/pkg.md', '__pycache__/cache.md',
                     'receipts/item.md'):
            with self.subTest(excluded=name):
                self.assert_not_created('projects/kitchen/' + name, 'excluded')
        self.assertFalse((self.vault / 'projects').exists())

    def test_note_create_workspace_config_cannot_override_safety_or_break_standard_roots(self):
        # Malicious workspace registry entries must never bypass reserved/root/traversal gates.
        registry, scopes = self.vault / workspaces.WORKSPACES_FILE, self.vault / projects.PROJECT_SCOPES_FILE
        registry.write_text(json.dumps({'schema_version': 1, 'workspaces': {'evil': {
            'id': 'evil', 'name': 'Evil', 'kind': 'general', 'lifecycle': 'active', 'rules_file': 'Kurallar.md',
            'note_roots': ['tasks', 'receipts', 'daily', 'raw', '../outside', '.hidden']}}}), encoding='utf-8')
        for source in ('Kurallar.md', 'tasks/x.md', 'receipts/x.md', 'daily/x.md', 'raw/x.md', '.hidden/x.md'):
            with self.subTest(source=source):
                self.assert_not_created(source)

        # Duplicate/conflicting or missing scope folders fail closed for note-create.
        (self.vault / 'areas/dup').mkdir(parents=True)
        registry.unlink()
        scopes.write_text(json.dumps({'shared_unscoped': False, 'folders': {
            'areas/dup': 'one', 'AREAS/DUP': 'two', 'areas/missing': 'ghost'}}), encoding='utf-8')
        for source in ('areas/dup/Kurallar.md', 'areas/missing/Kurallar.md'):
            with self.subTest(source=source):
                self.assert_not_created(source, 'note-edit')

        # Corrupted workspace/scope files fail closed for custom folders without breaking notes/ or projects/.
        (self.vault / 'projects').mkdir()
        for path in (registry, scopes):
            path.write_text('{broken json', encoding='utf-8')
        self.assert_not_created('areas/kitchen/Kurallar.md', 'note-edit')
        for source in ('notes/healthy.md', 'projects/kitchen/Kurallar.md'):
            self.create(source)

    def link(self, path, target, directory=True):
        try:
            path.symlink_to(target, target_is_directory=directory)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
            self.skipTest('symlink not permitted here: ' + str(exc))

    def test_links_under_projects_are_refused_before_any_listing(self):
        outside, inside = self.root / 'outside', self.vault / 'real-inside'
        for folder in (outside, inside, self.vault / 'projects/kitchen'):
            folder.mkdir(parents=True)
        (outside / 'Private-Plan.md').write_text('outside\n', encoding='utf-8', newline='\n')
        self.link(self.vault / 'projects/linked', outside)
        self.link(self.vault / 'projects/linked-inside', inside)
        self.link(self.vault / 'projects/kitchen/Kurallar.md', self.root / 'dangling.md', directory=False)
        for source in ('projects/linked/Kurallar.md', 'projects/linked/private-plan.md',
                       'projects/linked/sub/Kurallar.md', 'projects/linked-inside/Kurallar.md',
                       'projects/kitchen/Kurallar.md'):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, 'symlink') as caught:
                self.engine.note_create(source, 'Escape attempt.\n', {})
            self.assertNotIn('Private-Plan', str(caught.exception))
        self.assertEqual([path.name for path in outside.iterdir()], ['Private-Plan.md'])
        self.assertEqual(list(inside.iterdir()), [])
        self.assertFalse((self.root / 'dangling.md').exists())
        self.assert_no_journal()

    @unittest.skipUnless(os.name == 'nt', 'Windows junction test')
    def test_note_create_rejects_windows_junction_under_projects(self):
        real = self.vault / 'real'
        real.mkdir()
        (self.vault / 'projects').mkdir()
        # Even a junction named like a discovered '-Projects' root folder must be rejected.
        for name, source in (('projects/junction', 'projects/junction/Kurallar.md'),
                             ('Evil-Projects', 'Evil-Projects/kitchen/Kurallar.md')):
            with self.subTest(name=name):
                junction = self.vault / name
                done = subprocess.run(['cmd', '/c', 'mklink', '/J', str(junction), str(real)],
                                      capture_output=True, timeout=10)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.addCleanup(os.rmdir, junction)
                with self.assertRaisesRegex(ValueError, 'symlink|junction'):
                    self.engine.note_create(source, 'Junction escape.\n', {})
                self.assertEqual(list(real.iterdir()), [])
                self.assert_no_journal()

    def test_note_create_needs_an_existing_project_parent(self):
        # One project, one folder: note-create opens no second project root (managed AGENTS block).
        with self.assertRaises(ValueError) as caught:
            self.engine.note_create('projects/kitchen/Kurallar.md', 'Fresh vault.\n', {})
        self.assertIn("project parent folder 'projects' does not exist", str(caught.exception))
        self.assertIn('note-edit (expected_sha256: null and content)', str(caught.exception))
        self.assertEqual(list(self.vault.iterdir()), [])

        (self.vault / '🏰 300-Projects').mkdir()
        with self.assertRaises(ValueError) as caught:
            self.engine.note_create('projects/kitchen/Kurallar.md', 'Second root.\n', {})
        self.assertIn("use the existing project parent (🏰 300-Projects)", str(caught.exception))
        self.assertFalse((self.vault / 'projects').exists())
        self.assertEqual(
            self.engine.note_create('🏰 300-Projects/kitchen/Kurallar.md', 'Rules.\n', {})['status'],
            'succeeded')
        self.assert_no_journal()

    def test_note_create_refuses_another_spelling_of_an_existing_folder(self):
        # Project and workspace rules match case-insensitively; the write must not. On macOS and
        # Windows the alias used to land in the existing folder and then fail its readback.
        (self.vault / 'Projects' / 'Kitchen').mkdir(parents=True)
        (self.vault / 'Work').mkdir()
        workspaces.create_workspace(self.vault, 'work', note_roots=['Work/Notes'],
                                    rules_file='Work/Kurallar.md')
        (self.vault / 'Work' / 'Kurallar.md').write_text('# Work rules\n', encoding='utf-8', newline='\n')
        cases = (
            ('projects/kitchen/Kurallar.md', "'Projects' already exists"),
            ('Projects/kitchen/Kurallar.md', "'Projects/Kitchen' already exists"),
            ('work/Notes/a.md', "'Work' already exists"),
            ('Work/kurallar.md', "'Work/Kurallar.md' already exists"),
        )
        before = sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*'))
        for source, message in cases:
            with self.subTest(source=source):
                with self.assertRaisesRegex(ValueError, message + ' with another spelling'):
                    self.engine.note_create(source, 'Alias body.\n', {})
        self.assertEqual(sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*')),
                         before)
        self.assert_no_journal()
        self.assertEqual(
            self.engine.note_create('Projects/Kitchen/Kurallar.md', 'Rules.\n', {})['status'], 'succeeded')
        self.assertEqual(self.engine.note_create('Work/Notes/a.md', 'Note.\n', {})['status'], 'succeeded')

    def test_note_create_uses_the_stored_spelling_of_a_notes_or_knowledge_folder(self):
        # On macOS and Windows the note used to land in the existing folder and then be reported missing.
        for stored in ('knowledge/kavramlar', 'Notes/Saglik'):
            (self.vault / stored).mkdir(parents=True)
            (self.vault / stored / 'first.md').write_text('First note.\n', encoding='utf-8', newline='\n')
        if not (self.vault / 'knowledge/KAVRAMLAR').exists():
            self.skipTest('case-sensitive volume')
        self.engine.sync()
        before = sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*.md'))
        cases = (('knowledge/Kavramlar/faiz.md', 'knowledge/kavramlar/faiz.md'),
                 ('notes/saglik/ilac.md', 'Notes/Saglik/ilac.md'))
        for index, (source, stored) in enumerate(cases):
            with self.subTest(source=source):
                key = 'case-%d' % index
                created = self.engine.note_create(source, 'Compound interest.\n', {}, idempotency_key=key)
                self.assertEqual((created['status'], created['source']), ('succeeded', stored))
                self.assertEqual(self.indexed_record(stored)['source'], stored)
                for retry in (source, stored):
                    replay = self.engine.note_create(retry, 'Compound interest.\n', {}, idempotency_key=key)
                    self.assertEqual((replay['source'], replay['sha256']), (stored, created['sha256']))
                with self.assertRaisesRegex(ValueError, 'source exists'):
                    self.engine.note_create(source, 'Second body.\n', {})
        after = sorted(path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*.md'))
        self.assertEqual(after, sorted(before + [stored for _, stored in cases]))
        self.assert_no_journal()

    def test_note_create_never_opens_a_second_folder_for_a_registered_one(self):
        # On a disk that keeps letter case apart (the Linux default) another case is another folder.
        for index, stored in enumerate(('Notes/Proje', 'knowledge/Kavram')):
            (self.vault / stored).mkdir(parents=True)
            workspaces.create_workspace(self.vault, 'work-%d' % index, note_roots=[stored])
        if (self.vault / 'Notes/PROJE').exists():
            self.skipTest('case-insensitive volume')
        for stored, typed in (('Notes/Proje', 'Notes/proje'), ('knowledge/Kavram', 'knowledge/kavram')):
            with self.subTest(typed=typed):
                with self.assertRaisesRegex(ValueError, stored + "' already exists with another spelling"):
                    self.engine.note_create(typed + '/k2.md', 'Second folder.\n', {})
                self.assertFalse((self.vault / typed).exists())
                self.assertEqual(self.engine.note_create(stored + '/k2.md', 'Note.\n', {})['source'], stored + '/k2.md')
        # A folder nobody registered keeps its own rules: two spellings are two folders here.
        (self.vault / 'knowledge/Serbest').mkdir()
        self.assertEqual(self.engine.note_create('knowledge/serbest/a.md', 'Note.\n', {})['status'], 'succeeded')
        self.assert_no_journal()


if __name__ == '__main__':
    unittest.main()
