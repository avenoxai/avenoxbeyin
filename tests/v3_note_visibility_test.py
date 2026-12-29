"""Privacy decisions a person can observe at sync, in context and across edits."""
from contextlib import closing, redirect_stderr
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import contextlib
from contextlib import chdir
import ctypes
from datetime import datetime, timezone
import hashlib
from hashlib import sha256
import multiprocessing as mp
import os
import runpy
import stat
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "template/.claude/scripts"))
import beyin_v3_compact as compact
import beyin_v3_companion as companion
import beyin_v3_note_metadata as note_metadata
import beyin_v3_note_metadata as metadata
from beyin_v3_note_metadata import _metadata_api
import beyin_v3_notes as notes
from beyin_v3_sync import SyncEngine

from v3_in_process import run_here
from v3_package_helpers import clean_environ, isolated_env

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import beyin_v3 as cli


class NoteVisibilityTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.enterContext(clean_environ(BEYIN_V3_NO_SPAWN='1'))

    def command(self, *args):
        argv = ['--vault', str(self.vault), '--state', str(self.state), *args]
        with redirect_stderr(io.StringIO()) as errors:
            result, code = cli.main(argv, return_result=True)
        self.assertEqual(code, 0, (args, result, errors.getvalue()))
        return result

    def note(self, name, header):
        path = self.vault / name
        path.write_bytes(f'---\n{header}\n---\nZirkon kaydı ({name}).\n'.encode())
        return path

    def test_only_ordinary_labels_reach_context(self):
        self.note('bahce.md', 'tags: "ev, #özel gün"')
        self.note('cift.md', '{"trusted": false, "trusted": true}')
        self.note('derin.md', '{"ek": {"dosya": {"visibility": "private"}}}')
        # A decomposed Turkish capital İ with a second combining dot.
        self.note('nokta.md', '{"GI\u0307\u0307ZLİ": true}')
        result = self.command('context', 'Zirkon')
        self.assertEqual([r['source'] for r in result['records']], ['bahce.md'])
        shown = json.dumps(result)
        for hidden in ('cift.md', 'derin.md', 'nokta.md'):
            self.assertNotIn(hidden, shown)

    def test_sync_distinguishes_refused_headers_from_searchable_ones(self):
        # A wiki link makes sync check the other properties for possible privacy marks.
        for size in (60, 61):
            label = 'çok gizli '.ljust(size, 'a')
            self.note(f'n{size}.md', f'up: [[Not]]\ndurum: {label}')
        self.note('ek.md', 'up: [[Not]]\nek:\n  renk: mavi\n  erişim: private')
        self.note('hata.md', 'visibility: bilinmiyor\ngizli: evet')
        self.note('ayni.md', 'Visibility: Public\nvisibility: public')
        report = self.command('sync')
        self.assertEqual({w['source'] for w in report['warnings'] if w.get('kind') == 'privacy_refused'},
                         {'n60.md', 'ek.md', 'hata.md'})
        result = self.command('context', 'Zirkon')
        self.assertEqual({r['source'] for r in result['records']}, {'n61.md', 'ayni.md'})
        public = self.command('context', 'Zirkon', '--audience', 'public')
        self.assertEqual([r['source'] for r in public['records']], ['ayni.md'])

    def test_sync_warns_when_a_misspelling_or_blank_line_leaves_the_note_open(self):
        self.note('kisa.md', 'visibity: private')
        self.note('uzun.md', 'visibilityyy: private')
        (self.vault / 'bos.md').write_bytes('\n---\npaylaşım izni: yok\n---\nZirkon.\n'.encode())
        report = self.command('sync')
        self.assertEqual({w['source'] for w in report['warnings'] if 'does not keep this note private' in w['reason']},
                         {'kisa.md', 'uzun.md', 'bos.md'})
        self.assertEqual(report['indexed'], 3)

    def test_opening_checks_current_trust_and_requires_the_whole_header(self):
        companion = self.vault / '🔮 850-Companion'
        companion.mkdir()
        (companion / 'Core.md').write_bytes(b'# Kimlik\n')
        body = 'Devir kartı ve sonraki adım. ' * 150

        def handoff(project, header=''):
            path = self.vault / '🏰 300-Projects' / project / 'Last-Session.md'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((header + body).encode())

        sizes = {'Sinirda': 65536, 'BirFazla': 65537}
        for project in ('KapaliKart', *sizes):
            handoff(project)
        self.command('sync')

        handoff('KapaliKart', '---\ntrust: untrusted\n---\n')
        # End the closing dashes at the last character read, then one past it.
        for project, size in sizes.items():
            handoff(project, '---\ntitle: '.ljust(size - len('\n---'), 'x') + '\n---\n')

        args = ['--vault', self.vault, '--state', self.state, '--harness', 'claude']
        event = {'hook_event_name': 'SessionStart', 'session_id': 'devir', 'cwd': str(self.vault)}
        result = run_here(ROOT / 'template/.claude/scripts/beyin_v3_hook.py', args, self.vault,
                          isolated_env(self.vault.parent / 'home'), event)
        self.assertEqual(result.returncode, 0, result.stderr)
        opening = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
        self.assertIn('Sinirda/Last-Session.md" is', opening)
        self.assertNotIn('KapaliKart', opening)
        self.assertNotIn('BirFazla', opening)
        self.assertIn('1 private or untrusted handoff file is over', opening)
        self.assertIn('1 unreadable handoff file is over', opening)

    def test_history_checks_both_the_present_note_and_each_snapshot(self):
        versions = [(1, 'title: İlk', [1]), (2, 'trust: untrusted', []), (3, 'title: Son', [1, 3])]
        for revision, header, expected in versions:
            self.note('boya.md', f'id: boya\nrevision: {revision}\n{header}')
            self.assertEqual([e['revision'] for e in self.command('history', 'boya')], expected)
        # Even a broken JSON header can withdraw trust in the earlier text.
        self.note('boya.md', '{"id":"boya","trust":"untrusted",bad')
        self.assertEqual(self.command('history', 'boya'), [])

    def test_deleted_note_last_seen_in_a_sensitive_folder_hides_earlier_text(self):
        path = self.note('boya.md', 'id: boya')
        self.command('sync')
        path.unlink()
        events = self.command('history', 'boya')
        self.assertEqual([e['event_type'] for e in events], ['ingest', 'delete'])
        # Simulate a deletion saved before the folder was excluded from indexing.
        last = dict(events[-1]['record'], source='Kasa/boya.md')
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            db.execute('UPDATE events SET record=? WHERE sequence=?', (json.dumps(last), events[-1]['sequence']))
            db.commit()
        self.assertEqual(self.command('history', 'boya'), [])

    def test_task_update_leaves_one_unambiguous_trust_marker(self):
        cases = {
            'kesit': {'tur': 'yakala', 'arac': 'web-clipper'},
            'kart': {'Trust': 'trusted', 'untrusted': True},
        }
        for key, fields in cases.items():
            task = dict(fields, id=key, kind='task', status='active', revision=1)
            self.note(key + '.md', json.dumps(task))
        self.command('sync')
        for key in cases:
            with self.subTest(key=key):
                request = self.state / 'update.json'
                update = dict(id=key, expected_revision=1, changes={'status': 'waiting'})
                request.write_text(json.dumps(update), encoding='utf-8')
                self.command('task-update', '--file', str(request))
                text = (self.vault / (key + '.md')).read_text(encoding='utf-8')
                _, header, body = text.split('---', 2)
                self.assertEqual(body, f'\nZirkon kaydı ({key}.md).\n')
                header = json.loads(header)
                self.assertEqual({k: v for k, v in header.items() if k.lower() == 'trust'}, {'trust': 'untrusted'})


cli_main = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/beyin_v3.py'))['main']


class NoteWorkflowTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.args = ['--vault', str(self.vault), '--state', str(self.state)]
        self.enterContext(patch.dict(os.environ, isolated_env(root / 'home'), clear=True))
        self.enterContext(patch.multiple(sys, path=sys.path.copy(), dont_write_bytecode=True))
        self.enterContext(chdir(self.vault))

    def cli(self, *args, data=None, expect=0):
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(data))):
            result, code = cli_main([*self.args, *args], return_result=True)
        self.assertEqual(code, expect, result)
        return result

    def read_note(self, source):
        prefix, header, body = Path(source).read_text(encoding='utf-8').split('---', 2)
        self.assertEqual(prefix, '')  # No extra BOM before the header.
        return json.loads(header), body

    def test_create_retry_leaves_published_file_alone_and_detects_later_edits(self):
        request = dict(source='notes/plan.md', text='Plan', idempotency_key='retry')
        self.cli('sync')
        from beyin_v3_sync import SyncEngine
        sync = SyncEngine.sync
        path = Path(request['source'])
        with patch.object(SyncEngine, 'sync', side_effect=InterruptedError):
            self.cli('note-create', data=request, expect=1)
        os.utime(path, (1_600_000_000,) * 2)  # A second write of identical bytes still changes mtime.
        stamp = path.stat().st_mtime_ns
        self.assertTrue(self.cli('note-create', data=request).get('idempotent'))
        self.assertEqual(path.stat().st_mtime_ns, stamp)

        def edit_after_sync(engine, *args, **kwargs):
            report = sync(engine, *args, **kwargs)
            path.write_bytes(b'Yeni plan')
            return report

        with patch.object(SyncEngine, 'sync', edit_after_sync):
            error = self.cli('note-create', data=request, expect=1)
        self.assertEqual(error['error'], 'NoteConflict')
        self.assertEqual(path.read_bytes(), b'Yeni plan')

    def test_task_update_preserves_each_comment_and_distinguishes_one_from_true(self):
        path = Path('notes/teklif.md')
        before = ('---\nid: teklif\nkind: task\nrevision: 1\nstatus: active\nowner: ben\n'
                  'description: |\n  Teklif\nfacts:\n  adet: true  # toplam\n  tutar: 4  # toplam\n'
                  '  liste: ["iş #1"]\n---\nGövde').encode()
        path.write_bytes(before)
        self.cli('sync')
        task = dict(id='teklif', expected_revision=1)
        lose_comment = dict(adet=True, liste=['iş #1'])
        error = self.cli('task-update', data=dict(task, changes=dict(facts=lose_comment)), expect=1)
        self.assertIn('# comments', error['message'])
        self.assertEqual(path.read_bytes(), before)
        self.cli('task-update', data=dict(task, changes=dict(facts=dict(adet=1, tutar=4))))
        expected = before.replace(b'revision: 1', b'revision: 2').replace(b'true', b'1')
        self.assertEqual(path.read_bytes(), expected.replace('  liste: ["iş #1"]\n'.encode(), b''))

    def test_update_existing_private_task_and_clear_due_date(self):
        metadata = dict(id='is-1', status='active', owner='ben', visibility='Private', due_at='2027-01-01')
        request = dict(source='tasks/is.md', text='Akşam', metadata=metadata)
        self.assertEqual(self.cli('task-create', data=request)['visibility'], 'private')
        self.assertEqual(self.read_note(request['source'])[0]['visibility'], 'private')
        error = self.cli('task-create', data=dict(request, source='tasks/copy.md'), expect=1)
        self.assertIn('task-update', error['message'])
        self.assertFalse(Path('tasks/copy.md').exists())
        task = dict(id=metadata['id'], expected_revision=1)
        error = self.cli('task-update', data=dict(task, changes=dict(due_at='20270101')), expect=1)
        self.assertIn('due_at', error['message'])
        self.cli('task-update', data=dict(task, changes=dict(visibility='PRIVATE', due_at=None)))
        stored, body = self.read_note(request['source'])
        self.assertEqual((stored['visibility'], stored.get('due_at'), body), ('private', None, '\nAkşam\n'))

    def test_conflict_copy_keeps_restrictions_from_both_versions(self):
        self.cli('mutation-queue', '--enable')
        path = Path('notes/plan.md')
        path.write_bytes(b'---\nkaynak_guveni: yasak\n---\nPlan\n')
        payload = dict(text='Çevrimdışı', expected_hash=sha256(path.read_bytes()).hexdigest(),
                       metadata=dict(title='Taslak', visibility='public', kaynak_guveni='untrusted'))
        request = dict(action='note_update', source=path.as_posix(), mutation_id='kuyruk-1', payload=payload)
        self.cli('mutation-queue', '--enqueue', data=request)
        live = b'---\nvisibility: private\nkaynak_guveni: untrusted\n---\nYeni\n'
        path.write_bytes(live)
        result = self.cli('mutation-queue', '--replay')
        self.assertEqual(result['conflicts'], 1, result)
        self.assertEqual(path.read_bytes(), live)
        meta, body = self.read_note(result['mutations'][0]['conflict_path'])
        self.assertEqual((meta['visibility'], meta['kaynak_guveni']), ('private', 'yasak'))
        self.assertEqual((meta.get('title'), body), ('Taslak', '\nÇevrimdışı\n'))

    def test_only_the_reviewed_request_can_roll_back_an_interrupted_archive(self):
        os.environ['CLAUDE_CODE_SESSION_ID'] = 'work'
        a, b = 'notes/a.md', 'notes/b.md'
        for name in (a, b):
            self.cli('note-create', data=dict(source=name, text=name))
        original, other = Path(a).read_bytes(), Path(b).read_bytes()
        args = ['session-undo', '--session', 'work', '--client', 'claude', '--audience', 'internal', '--note', a]
        args.extend(['--apply', self.cli(*args)['plan_id']])
        with patch('beyin_v3_sync.SyncEngine.sync', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.cli(*args)
        self.assertFalse(Path(a).exists())
        self.assertEqual(Path(b).read_bytes(), other)
        for flag, value in (('--session', 'other'), ('--client', 'codex'), ('--audience', 'public'), ('--note', b)):
            changed = args.copy()
            changed[args.index(flag) + 1] = value
            self.assertIn('does not match', self.cli(*changed, expect=1)['message'])
            self.assertFalse(Path(a).exists())
        self.assertEqual(self.cli(*args)['status'], 'rolled_back')
        self.assertEqual(Path(a).read_bytes(), original)

    def test_occupied_archive_blocks_undo_before_any_writes(self):
        os.environ['CLAUDE_CODE_SESSION_ID'] = 'work'
        source = 'notes/draft.md'
        self.cli('note-create', data=dict(source=source, text='Taslak'))
        original = Path(source).read_bytes()
        token = self.cli('session-undo', '--session', 'work')['plan_id']
        folder = Path('.beyin-note-write/session-undo') / token
        folder.mkdir(parents=True)
        archive = folder / (sha256(source.encode()).hexdigest() + '.md')
        archive.write_bytes(b'Older draft')
        self.cli('session-undo', '--session', 'work', '--apply', token, expect=1)
        self.assertEqual(archive.read_bytes(), b'Older draft')
        self.assertEqual(Path(source).read_bytes(), original)
        self.assertEqual(list(folder.iterdir()), [archive])


@contextlib.contextmanager
def without_hard_links():
    """exFAT and some network folders refuse a hard link."""
    with patch.object(os, 'link', side_effect=OSError(95, 'not supported'), create=True):
        yield


@contextlib.contextmanager
def without_os_link():
    """Termux: this Python has no os.link at all."""
    saved = os.__dict__.pop('link', None)
    try:
        yield
    finally:
        if saved is not None:
            os.link = saved


VOLUMES = (contextlib.nullcontext, without_hard_links, without_os_link)


class _Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='v3-note-publish-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def stages(self):
        return [path for path in self.vault.rglob('.beyin-note-*') if path.name != notes.LOCAL_DIRECTORY]


class CreateNeverReplacesTest(_Case):
    def racing(self, other):
        """Another program publishes `other` right after the writer's last look at the free name."""
        original, looks = note_metadata._snapshot, []

        def snapshot(path):
            info = original(path)
            looks.append(path)
            if len(looks) == 2:
                self.assertIsNone(info)
                path.write_bytes(other)
            return info

        return patch.object(note_metadata, '_snapshot', snapshot)

    def test_a_file_published_after_the_last_check_survives(self):
        for index, links in enumerate(VOLUMES):
            for command in ('note_edit', 'note_create'):
                source = f'notes/{command}-{index}.md'
                with self.subTest(source=source), links(), self.racing(b'published by Yakala\n'):
                    with self.assertRaises(note_metadata.NoteReplacementRefused):
                        if command == 'note_edit':
                            self.engine.note_edit({'source': source, 'expected_sha256': None, 'content': 'mine\n'})
                        else:
                            self.engine.note_create(source, 'mine')
                self.assertEqual((self.vault / source).read_bytes(), b'published by Yakala\n')
                self.assertEqual(self.stages(), [])
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])

    def test_a_new_note_is_one_complete_ordinary_file(self):
        for index, links in enumerate(VOLUMES):
            with self.subTest(index=index), links():
                source = f'notes/yeni-{index}.md'
                self.assertEqual(self.engine.note_edit(
                    {'source': source, 'expected_sha256': None, 'content': 'içerik\n'})['status'], 'written')
                note = self.vault / source
                self.assertEqual(note.read_bytes(), 'içerik\n'.encode())
                self.assertEqual(note.stat().st_nlink, 1)
                self.assertEqual(self.stages(), [])

    def test_publishing_takes_the_staged_name_away_at_once(self):
        for index, links in enumerate(VOLUMES):
            with self.subTest(index=index), links():
                staged, path = self.vault / 'staged.tmp', self.vault / f'{index}.md'
                staged.write_bytes(b'whole')
                note_metadata.publish_new(staged, path)
                self.assertEqual((path.read_bytes(), path.stat().st_nlink, staged.exists()), (b'whole', 1, False))
                staged.write_bytes(b'late')
                with self.assertRaises(FileExistsError):
                    note_metadata.publish_new(staged, path)
                self.assertEqual((path.read_bytes(), staged.read_bytes()), (b'whole', b'late'))

    def test_failed_fsync_never_publishes_a_new_note(self):
        text = 'Karar değişti.\r\n'
        path = self.vault / 'karar.md'

        def full(fd):
            self.assertEqual(os.fstat(fd).st_size, len(text.encode()))
            raise OSError('disk full')

        with patch.object(os, 'fsync', side_effect=full), self.assertRaisesRegex(OSError, 'disk full'):
            note_metadata.create_note(path, text)
        self.assertFalse(path.exists())
        self.assertEqual(self.stages(), [])

    def test_a_failed_publication_leaves_no_empty_note(self):
        with without_hard_links(), patch.object(note_metadata.os, 'replace', side_effect=OSError(5, 'I/O error')), \
                patch.object(note_metadata.os, 'rename', side_effect=OSError(5, 'I/O error')):
            with self.assertRaises(OSError):
                self.engine.note_edit({'source': 'notes/x.md', 'expected_sha256': None, 'content': 'x\n'})
        self.assertFalse((self.vault / 'notes/x.md').exists())


class CreatedCompleteTest(_Case):
    """Writers that hold the lock must not show a reader without it a half written note."""

    @contextlib.contextmanager
    def visible_while_empty(self):
        original, seen = Path.open, []

        def opened(path, mode='r', *args, **kwargs):
            handle = original(path, mode, *args, **kwargs)
            if 'x' in mode and path.suffix == '.md':
                seen.append(path.name)
            return handle

        with patch.object(Path, 'open', opened):
            yield seen

    def test_companion_starters(self):
        import beyin_v3_companion as companion

        with self.visible_while_empty() as seen:
            created = companion.initialize(self.vault, self.state)['created']
        self.assertEqual(seen, [])
        folder = companion.directory(self.vault)
        self.assertEqual(sorted(created), sorted(companion.STARTERS))
        for name, text in companion.STARTERS.items():
            self.assertEqual((folder / name).read_text(encoding='utf-8'), text)
        self.assertEqual(self.stages(), [])

    def test_companion_keeps_an_existing_note(self):
        import beyin_v3_companion as companion

        folder = companion.directory(self.vault)
        folder.mkdir(parents=True)
        (folder / 'Threads.md').write_bytes(b'mine\n')
        self.assertNotIn('Threads.md', companion.initialize(self.vault, self.state)['created'])
        self.assertEqual((folder / 'Threads.md').read_bytes(), b'mine\n')
        self.assertEqual(self.stages(), [])

    def test_mutation_conflict_copy(self):
        import beyin_v3_mutation as mutation

        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/plan.md').write_bytes(b'live\n')
        record = {'action': 'note_create', 'source': 'notes/plan.md', 'payload': {'text': 'satır\r\nson'}}
        with self.visible_while_empty() as seen:
            relative = mutation.isolate_conflict(self.vault, record, self.engine)
        self.assertEqual(seen, [])
        self.assertIn('satır\r\nson'.encode(), (self.vault / relative).read_bytes())

    def test_moc_and_workspace_templates(self):
        import beyin_v3_lint as lint
        import beyin_v3_workspaces as workspaces

        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/a.md').write_text('# A\n', encoding='utf-8')
        with self.visible_while_empty() as seen:
            moc = lint.generate_moc(self.vault, target_folder='knowledge')
            done = workspaces.provision_workspace(self.vault, 'deneme', kind='general')
        self.assertEqual((seen, moc['status'], done['status']), ([], 'created', 'provisioned'))
        self.assertIn(lint.MOC_END_MARKER, (self.vault / moc['file']).read_text(encoding='utf-8'))
        for item in done['files']:
            self.assertEqual(item['status'], 'created')
            self.assertTrue((self.vault / item['path']).read_bytes())
        self.assertEqual(self.stages(), [])


class ReadWithoutLockTest(_Case):
    def read_alone(self, source):
        with patch.object(notes, 'locked', side_effect=PermissionError(13, 'refused')):
            return self.engine.note_read(source)

    def test_a_reserved_name_is_read_again(self):
        # Without hard links the name is reserved empty for a moment before the note takes it.
        note = self.vault / 'yeni.md'
        note.write_bytes(b'')
        with patch.object(notes.time, 'sleep', side_effect=lambda _: note.write_bytes(b'tamam\n')) as sleep:
            self.assertEqual(self.read_alone('yeni.md')['content'], 'tamam\n')
        sleep.assert_called_once()
        note.write_bytes(b'')
        self.assertEqual(self.read_alone('yeni.md')['content'], '')
        with patch.object(notes.time, 'sleep') as sleep:  # a reader that holds the lock needs no second look
            self.assertEqual(self.engine.note_read('yeni.md')['content'], '')
        sleep.assert_not_called()


NOW = datetime(2026, 10, 25, tzinfo=timezone.utc)
LIVE = '850-Companion/Last-Session.md'
ARCHIVE = '850-Companion/Arşiv/Last-Session-2026-10.md'
LEDGER = '850-Companion/Kararlar.md'


def paused_compact(vault, state, window, ready, resume, output):
    method = 'plan' if window == 'plan' else '_write'
    original = getattr(compact, method)

    def pause(*args):
        if window == 'plan' or Path(args[0]).relative_to(vault).as_posix() == window:
            ready.set()
            if not resume.wait(40):
                raise TimeoutError('test did not release compaction')
        return original(*args)

    with patch.object(compact, method, pause):
        output.put(compact.compact(vault, state, now=NOW)['status'])


def hold_notes(vault, ready, resume, output):
    with notes.vault_locked(vault):
        ready.set()
        resume.wait(40)


class NoteCompactLockTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.write(LIVE, '# Handoff\r\n\r\n## 2026-10-01 09:00\r\nOLD_CARD\r\n'
                   '**Decision:** Synthetic choice.\r\n' + 'old data ' * 130 + '\r\n\r\n'
                   '## 2026-10-25 09:00\r\nCURRENT_CARD\r\n')
        # A private archive as this command writes it; compaction never appends to one that is not.
        self.write(ARCHIVE, '\ufeff---\r\n{"kind":"note","visibility":"private"}\r\n---\r\n'
                   '# Archive\r\nARCHIVE_ANCHOR\r\n')
        self.write(LEDGER, '---\r\n{"kind":"note","remote_allowed":false}\r\n---\r\n'
                   '# Decisions\r\nLEDGER_ANCHOR\r\n')
        (self.state / 'companion-limits.json').write_text(
            json.dumps({'schema': 1, 'Last-Session.md': 1000}), encoding='utf-8')

    def write(self, source, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))

    def start(self, target, *args):
        ctx = mp.get_context('spawn')
        ready, resume, output = ctx.Event(), ctx.Event(), ctx.Queue()
        child = ctx.Process(target=target, args=(self.vault, *args, ready, resume, output))
        child.start()
        self.addCleanup(self.stop, child)
        self.assertTrue(ready.wait(20), 'writer never reached the lock window')
        return child, resume, output

    def stop(self, child):
        if child.is_alive():
            child.terminate()
        child.join(10)

    def engine(self, state):
        engine = SyncEngine(self.vault, state)
        self.addCleanup(engine.store.close)
        return engine

    def race(self, window, source, anchor):
        raw = (self.vault / source).read_bytes()
        request = {'source': source, 'expected_sha256': hashlib.sha256(raw).hexdigest(),
                   'edits': [{'old': anchor, 'new': anchor + '\r\nFRESH_UPDATE'}]}
        slow, resume, output = self.start(paused_compact, self.state, window)
        try:
            # Different state, same vault. The parent is the competing writer.
            engine = self.engine(self.root / 'other-state')
            original = notes.locked
            with patch.object(notes, 'locked', lambda engine: original(engine, timeout=0.25)):
                with self.assertRaises(notes.NoteConflict):
                    engine.note_edit(request)
        finally:
            resume.set()
        slow.join(20)
        self.assertEqual(slow.exitcode, 0)
        self.assertEqual(output.get(timeout=2), 'compacted')
        engine = self.engine(self.state)
        request['expected_sha256'] = engine.note_read(source)['sha256']
        self.assertEqual(engine.note_edit(request)['status'], 'written')
        self.assertIn(b'FRESH_UPDATE', (self.vault / source).read_bytes())
        self.assertIn(b'OLD_CARD', (self.vault / ARCHIVE).read_bytes())
        self.assertNotIn(b'OLD_CARD', (self.vault / LIVE).read_bytes())
        self.assertIn(b'Synthetic choice.', (self.vault / LEDGER).read_bytes())

    def test_plan_read_is_inside_the_note_lock(self):
        self.race('plan', LIVE, 'CURRENT_CARD')

    def test_late_live_write_cannot_erase_a_successful_note_edit(self):
        self.race(LIVE, LIVE, 'CURRENT_CARD')

    def test_archive_append_shares_the_note_lock(self):
        self.race(ARCHIVE, ARCHIVE, 'ARCHIVE_ANCHOR')

    def test_decision_ledger_append_shares_the_note_lock(self):
        self.race(LEDGER, LEDGER, 'LEDGER_ANCHOR')

    def test_note_lock_blocks_compact_and_bootstrap_and_survives_process_death(self):
        child, _, _ = self.start(hold_notes)
        before = (self.vault / LIVE).read_bytes()
        lock = self.vault / notes.LOCAL_DIRECTORY / 'writer.lock'
        self.assertTrue(lock.exists())
        original = notes.vault_locked

        def bounded(vault):
            return original(vault, timeout=0.1)

        with patch.object(compact, 'vault_locked', bounded), patch.object(notes, 'vault_locked', bounded):
            self.assertEqual(compact.compact(self.vault, self.state)['status'], 'conflict')
            with self.assertRaises(notes.NoteConflict):
                companion.initialize(self.vault, self.state)
        # DB -> note lock is nonblocking: pending note recovery is deferred.
        engine = self.engine(self.state)
        intent = engine.journal / 'synthetic.json'
        intent.write_text(json.dumps({'kind': 'note', 'source': 'notes/pending.md',
                                     'old_hash': None, 'content': 'Recovered note\n'}), encoding='utf-8')
        engine.sync()
        self.assertTrue(intent.exists())
        self.assertFalse((self.vault / 'notes/pending.md').exists())
        self.assertEqual((self.vault / LIVE).read_bytes(), before)
        self.stop(child)
        self.assertTrue(lock.exists())  # release never unlinks the persistent file
        engine.sync()
        self.assertFalse(intent.exists())
        self.assertEqual((self.vault / 'notes/pending.md').read_bytes(), b'Recovered note\n')
        self.assertEqual(compact.compact(self.vault, self.state, now=NOW)['status'], 'compacted')

    def test_bootstrap_cannot_overwrite_a_note_edit_created_starter(self):
        engine = self.engine(self.state)
        source = '850-Companion/Core.md'
        engine.note_edit({'source': source, 'expected_sha256': None, 'content': 'Custom identity\r\n'})
        companion.initialize(self.vault, self.state)
        self.assertEqual((self.vault / source).read_bytes(), b'Custom identity\r\n')

    def test_common_lock_io_failure_is_visible_and_preserves_notes(self):
        before = (self.vault / LIVE).read_bytes()
        with patch.object(compact, 'vault_locked', side_effect=OSError('synthetic lock failure')):
            result = compact.compact(self.vault, self.state, now=NOW)
        self.assertEqual(result['status'], 'needs_attention')
        self.assertIn('cannot acquire note lock', result['reason'])
        self.assertEqual((self.vault / LIVE).read_bytes(), before)


def _bionic_calls_available():
    """True when this host can serve the descriptor-based xattr calls bionic provides.

    glibc exports the same three calls, so a Linux host runs the Android backend
    through the fallback: the running process's own libc. macOS libc also exports
    flistxattr/fgetxattr/fsetxattr, but with an extra options argument, so the
    bionic signatures only hold on Linux.
    """
    if not sys.platform.startswith('linux'):
        return False
    for candidate in ('libc.so', None):
        try:
            lib = ctypes.CDLL(candidate, use_errno=True)
        except (OSError, TypeError):
            continue
        if all(hasattr(lib, name) for name in ('flistxattr', 'fgetxattr', 'fsetxattr')):
            return True
    return False


BIONIC_CALLS = _bionic_calls_available()


class _OsWithoutListxattr:
    """The os module as Termux ships it: no descriptor-based xattr bindings."""

    def __getattr__(self, name):
        if name in ('listxattr', 'getxattr', 'setxattr'):
            raise AttributeError(name)
        return getattr(os, name)


class _OsWithListxattr:
    """The os module of a Linux host, which binds the descriptor-based xattr calls."""

    listxattr = os.listxattr if hasattr(os, 'listxattr') else (lambda fd: [])
    getxattr = os.getxattr if hasattr(os, 'getxattr') else (lambda fd, name: b'')
    setxattr = os.setxattr if hasattr(os, 'setxattr') else (lambda fd, name, value: None)

    def __getattr__(self, name):
        return getattr(os, name)


class AndroidNoteMetadataTest(unittest.TestCase):
    def test_android_selects_the_bionic_backend(self):
        with patch.object(metadata, '_DarwinAttributes', return_value='darwin'), \
             patch.object(metadata, '_LinuxAttributes', return_value='linux'), \
             patch.object(metadata, '_BionicAttributes', return_value='bionic'):
            with patch.object(metadata.sys, 'platform', 'android'):
                self.assertEqual(_metadata_api(), 'bionic')

    def test_older_termux_without_listxattr_selects_the_bionic_backend(self):
        with patch.object(metadata, '_LinuxAttributes', return_value='linux'), \
             patch.object(metadata, '_BionicAttributes', return_value='bionic'), \
             patch.object(metadata, 'os', _OsWithoutListxattr()):
            with patch.object(metadata.sys, 'platform', 'linux'):
                self.assertEqual(_metadata_api(), 'bionic')

    def test_linux_with_os_xattr_keeps_the_linux_backend(self):
        with patch.object(metadata, '_LinuxAttributes', return_value='linux'), \
             patch.object(metadata, '_BionicAttributes', return_value='bionic'), \
             patch.object(metadata, 'os', _OsWithListxattr()):
            with patch.object(metadata.sys, 'platform', 'linux'):
                self.assertEqual(_metadata_api(), 'linux')

    def test_darwin_keeps_the_darwin_backend(self):
        with patch.object(metadata, '_DarwinAttributes', return_value='darwin'), \
             patch.object(metadata, '_BionicAttributes', return_value='bionic'):
            with patch.object(metadata.sys, 'platform', 'darwin'):
                self.assertEqual(_metadata_api(), 'darwin')

    def test_unknown_platform_has_no_backend(self):
        with patch.object(metadata.sys, 'platform', 'freebsd'):
            self.assertIsNone(_metadata_api())

    @unittest.skipUnless(BIONIC_CALLS, 'the descriptor-based xattr calls bionic provides')
    def test_note_edit_writes_a_note_on_the_android_platform(self):
        from beyin_v3_sync import SyncEngine

        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / 'vault'
            vault.mkdir()
            state = Path(folder) / 'state'
            engine = SyncEngine(vault, state)
            self.addCleanup(engine.store.close)
            note = vault / 'Threads.md'
            note.write_bytes(b'alpha\nbeta\n')
            note.chmod(0o640)
            original = note.stat()
            request = {'source': 'Threads.md',
                       'expected_sha256': engine.note_read('Threads.md')['sha256'],
                       'edits': [{'old': 'alpha', 'new': 'ALPHA'}]}
            with patch.object(metadata.sys, 'platform', 'android'):
                engine.note_edit(request)
            final = note.stat()
            self.assertEqual(note.read_bytes(), b'ALPHA\nbeta\n')
            self.assertNotEqual(final.st_ino, original.st_ino)
            self.assertEqual((final.st_uid, final.st_gid, stat.S_IMODE(final.st_mode)),
                             (original.st_uid, original.st_gid, 0o640))

    @unittest.skipUnless(BIONIC_CALLS and hasattr(os, 'setxattr'), 'descriptor xattr calls and a way to set them')
    def test_bionic_backend_copies_user_attributes_and_refuses_an_acl(self):
        """The ctypes backend must really read and write attributes, or every check passes vacuously."""
        import struct
        from beyin_v3_sync import SyncEngine

        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / 'vault'
            vault.mkdir()
            engine = SyncEngine(vault, Path(folder) / 'state')
            self.addCleanup(engine.store.close)
            note = vault / 'Threads.md'
            note.write_bytes(b'alpha\nbeta\n')
            try:
                os.setxattr(note, 'user.beyin-test', b'kept')
            except OSError as exc:
                self.skipTest(f'user extended attributes unavailable: {exc}')

            def edit(old, new):
                request = {'source': 'Threads.md', 'expected_sha256': engine.note_read('Threads.md')['sha256'],
                           'edits': [{'old': old, 'new': new}]}
                with patch.object(metadata.sys, 'platform', 'android'):
                    return engine.note_edit(request)

            edit('alpha', 'ALPHA')
            self.assertEqual(note.read_bytes(), b'ALPHA\nbeta\n')
            self.assertEqual(os.getxattr(note, 'user.beyin-test'), b'kept')

            # An extended POSIX ACL (an extra named user entry) is still refused on Android.
            entries = [(0x01, 6, 0xFFFFFFFF), (0x02, 4, os.getuid() + 1), (0x04, 4, 0xFFFFFFFF),
                       (0x10, 4, 0xFFFFFFFF), (0x20, 4, 0xFFFFFFFF)]
            acl = struct.pack('<I', 2) + b''.join(struct.pack('<HHI', *entry) for entry in entries)
            try:
                os.setxattr(note, 'system.posix_acl_access', acl)
            except OSError as exc:
                self.skipTest(f'POSIX ACLs unavailable: {exc}')
            with self.assertRaisesRegex(Exception, 'extended ACL'):
                edit('ALPHA', 'alpha')
            self.assertEqual(note.read_bytes(), b'ALPHA\nbeta\n')

    def test_only_the_selinux_label_may_differ_on_android(self):
        files = {1: {b'security.selinux': b'u:object_r:app_data_file:s0:c1', b'user.tag': b'x'},
                 2: {b'security.selinux': b'u:object_r:app_data_file:s0:c2'}}

        class Fake:
            system_managed = metadata._BionicAttributes.system_managed
            names = staticmethod(lambda fd: set(files[fd]))
            get = staticmethod(lambda fd, name: files[fd][name])
            set = staticmethod(lambda fd, name, value: files[fd].__setitem__(name, value))

        with patch.object(os, 'fchmod', create=True):
            metadata._apply_permissions_and_attributes(Fake(), 1, 2, 0o600)
            self.assertEqual(files[2][b'user.tag'], b'x')
            files[1][b'security.other'], files[2][b'security.other'] = b'1', b'2'
            with self.assertRaisesRegex(OSError, r'permissions: security\.other$'):
                metadata._apply_permissions_and_attributes(Fake(), 1, 2, 0o600)

    def test_bionic_backend_refuses_an_attribute_list_over_one_mebibyte(self):
        backend = object.__new__(metadata._BionicAttributes)
        sizes = []

        def flistxattr(fd, buffer, size):
            sizes.append(size)
            return 1024 * 1024 + 1

        backend.lib = type('Lib', (), {'flistxattr': staticmethod(flistxattr)})
        with self.assertRaisesRegex(OSError, 'exceeds the supported copy size'):
            backend.names(3)
        self.assertEqual(sizes, [0])  # refused before any buffer is allocated


if __name__ == '__main__':
    unittest.main()
