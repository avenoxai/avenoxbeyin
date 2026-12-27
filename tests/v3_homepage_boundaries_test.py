"""Homepage trust, scope and recovery after partially completed edits."""
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, ScratchDirectory, isolated_env

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_homepages import CELL
from beyin_v3_notes import NoteConflict, NotePartialWrite
from beyin_v3_sync import SyncEngine, parse, render

main = runpy.run_path(str(ROOT / 'scripts/beyin_v3.py'))['main']
UNTRUSTED = ({'trust': 'untrusted'}, {'trusted': False},
             {'status': 'untrusted'}, {'kind': 'untrusted'})


class PageCase(unittest.TestCase):
    errors = (1, 2)

    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.env = isolated_env(self.root / 'home')
        self.enterContext(patch.dict(os.environ, self.env, clear=True))

    def cli(self, *args, ok=True, stdin=''):
        argv = ['--vault', str(self.vault), '--state', str(self.state), '--json', *args]
        with patch.object(sys, 'stdin', io.StringIO(stdin)), patch.object(sys, 'stderr', io.StringIO()):
            result, code = main(argv, return_result=True)
        self.assertIn(code, (0,) if ok else self.errors, result)
        return result

    def submit(self, command, request, ok=True):
        return self.cli(command, '--file', '-', stdin=json.dumps(request), ok=ok)

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.vault.rglob('*.md')}

    def write(self, source, metadata, body):
        (self.vault / source).write_text(render(metadata, body), encoding='utf-8')

    def change(self, source, **changes):
        metadata, body = parse((self.vault / source).read_text(encoding='utf-8'))
        self.write(source, dict(metadata, **changes), body)


class BoundaryCase(PageCase):
    def setUp(self):
        super().setUp()
        self.page = 'notes/home/Page.md'
        self.source = 'notes/source/Record.md'
        for folder in ('notes/home', 'notes/source'):
            (self.vault / folder).mkdir(parents=True)
        self.reset()

    def reset(self, project='chosen'):
        for source in (self.page, self.source):
            (self.vault / source).unlink(missing_ok=True)
        (self.vault / '.beyin-projects.json').unlink(missing_ok=True)
        metadata = {'id': 'record', 'kind': 'note', 'facts': {'value': 'First'}}
        if project is not None:
            metadata['project'] = project
        self.write(self.source, metadata, '# Record\n')
        self.request = dict(source=self.page, expected_sha256=None, title='My page',
                            project=project, selections=[dict(source=self.source, fields=[dict(
                                field='facts.value', label='Value', editable=True)])])

    def create(self, ok=True):
        return self.submit('homepage-create', self.request, ok)

    def scopes(self, folders):
        (self.vault / '.beyin-projects.json').write_text(json.dumps(
            dict(folders=folders, shared_unscoped=True)), encoding='utf-8')

    def unscoped_existing(self):
        self.reset(project='')
        self.write(self.page, {'project': ''}, '# My page\nMy personal note.\n')
        self.request.pop('project')
        self.request['expected_sha256'] = hashlib.sha256((self.vault / self.page).read_bytes()).hexdigest()


class HomepageBoundariesTest(BoundaryCase):
    def deny_flow(self, side, metadata=None, folders=None):
        self.unscoped_existing() if folders else self.reset()
        self.create()
        if metadata:
            self.change(side, **metadata)
        if folders:
            self.scopes(folders)
        home = self.vault / self.page
        text = home.read_text(encoding='utf-8')
        # Divergence alone could prevent a write. Also try each direction separately.
        for source, shown in [('Remote', 'Local'), ('Remote', 'First'), ('First', 'Local')]:
            with self.subTest(source=source, shown=shown):
                self.change(self.source, facts={'value': source})
                home.write_text(text.replace('-->First<!--', f'-->{shown}<!--'), encoding='utf-8')
                before = self.snapshot()
                self.create(ok=False)
                self.assertEqual(before, self.snapshot())
                self.cli('sync')
                self.assertEqual(before, self.snapshot())

    def test_untrusted_note_cannot_create_replay_or_sync(self):
        for side in (self.source, self.page):
            for marker in UNTRUSTED:
                with self.subTest(side=side, marker=marker):
                    self.reset()
                    if side == self.source:
                        self.change(side, **marker)
                    else:
                        self.write(side, marker, '# My original heading\nMy note.\n')
                        self.request['expected_sha256'] = hashlib.sha256((self.vault / side).read_bytes()).hexdigest()
                    before = self.snapshot()
                    self.create(ok=False)
                    self.assertEqual(before, self.snapshot())
                    self.deny_flow(side, metadata=marker)

    def test_separate_projects_and_ambiguous_folders(self):
        blocked = [{'notes': 'alpha', folder: 'alpha', folder + '/': 'beta'}
                   for folder in ('notes/home', 'notes/source')]
        for folders in [{'notes/home': 'alpha', 'notes/source': 'beta'}, *blocked]:
            with self.subTest(folders=folders):
                self.unscoped_existing()
                self.scopes(folders)
                before = self.snapshot()
                self.create(ok=False)
                self.assertEqual(before, self.snapshot())
                self.deny_flow(self.source, folders=folders)

    def test_equal_effective_scope_and_explicit_project_precedence(self):
        for explicit in (None, 'chosen'):
            with self.subTest(explicit=explicit):
                self.reset(project=explicit)
                self.scopes({'notes/home': 'alpha', 'notes/source': 'alpha' if explicit is None else 'beta'})
                self.create()
                before = self.snapshot()
                self.assertEqual(self.create()['status'], 'unchanged')
                self.assertEqual(before, self.snapshot())
                self.change(self.source, facts={'value': 'Remote'})
                self.cli('sync')
                home = self.vault / self.page
                self.assertIn('-->Remote<!--', home.read_text(encoding='utf-8'))
                home.write_text(home.read_text(encoding='utf-8').replace('-->Remote<!--', '-->Local<!--'), encoding='utf-8')
                self.cli('sync')
                metadata, _ = parse((self.vault / self.source).read_text(encoding='utf-8'))
                self.assertEqual(metadata['facts']['value'], 'Local')

    def keyed_edit(self):
        self.create()
        home = self.vault / self.page
        raw = home.read_bytes()
        first = CELL.search(raw.decode('utf-8'))[0]
        return home, dict(source=self.page, expected_sha256=hashlib.sha256(raw).hexdigest(),
                       idempotency_key='homepage-edit', edits=[dict(old=first,
                           new=first.replace('-->First<!--', '-->Next<!--'))])

    def test_keyed_edit_replays_until_user_change(self):
        home, request = self.keyed_edit()
        answer = self.submit('note-edit', request)
        final = hashlib.sha256(home.read_bytes()).hexdigest()
        self.assertEqual(answer['sha256'], final)
        before = self.snapshot()
        replay = self.submit('note-edit', request)
        self.assertTrue(replay['idempotent'])
        self.assertEqual(replay['sha256'], final)
        self.assertEqual(before, self.snapshot())
        home.write_bytes(home.read_bytes() + b'\nMy newer personal note.\n')
        before = self.snapshot()
        self.submit('note-edit', request, ok=False)
        self.assertEqual(before, self.snapshot())

    def interrupted(self, user_edit=False):
        home, request = self.keyed_edit()
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        refresh = engine._refresh_homepages

        def interrupt(*args, **kwargs):
            refresh(*args, **kwargs)
            if user_edit:
                home.write_bytes(home.read_bytes() + b'\nMy latest personal note.\n')
            else:
                raise RuntimeError('interruption after cell refresh')

        with patch.object(engine, '_refresh_homepages', interrupt), self.assertRaises(NotePartialWrite):
            engine.note_edit(request)
        before = self.snapshot()
        if user_edit:
            with self.assertRaises(NoteConflict):
                engine.note_edit(request)
        else:
            answer = engine.note_edit(request)
            self.assertTrue(answer['idempotent'])
            self.assertEqual(answer['sha256'], hashlib.sha256(home.read_bytes()).hexdigest())
        self.assertEqual(before, self.snapshot())

    def test_interrupted_refresh_can_be_retried(self):
        self.interrupted()

    def test_concurrent_edit_prevents_retry(self):
        self.interrupted(user_edit=True)

    def test_explicit_source_matches_folder_home_and_deeper_valid_scope_overrides_block(self):
        self.reset(project=None)
        self.change(self.source, project='alpha')
        self.scopes({'notes/home': 'alpha', 'notes/source': 'beta'})
        self.create()
        self.reset(project=None)
        nested = 'notes/source/Nested/Record.md'
        (self.vault / nested).parent.mkdir()
        (self.vault / self.source).rename(self.vault / nested)
        self.source = nested
        self.request['selections'][0]['source'] = nested
        self.scopes({'notes/home': 'alpha', 'notes/source': 'alpha',
                     'notes/source/': 'beta', 'notes/source/Nested': 'alpha'})
        self.create()
        before = self.snapshot()
        self.assertEqual(self.create()['status'], 'unchanged')
        self.cli('sync')
        self.assertEqual(before, self.snapshot())


if __name__ == '__main__':
    unittest.main()
