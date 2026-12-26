"""`beyin.py triage` of an installed vault: every report form, private text, unreadable sources, due reviews.

Each run must leave the vault and the state folder byte for byte as they were, the very first one too.
"""
import builtins
import contextlib
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import unittest
from unittest import mock

from v3_in_process import as_text, beyin_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, run_python, snapshot

THREADS = ('# Threads\n## Active Threads\n### Stale 2000-01-01\n### Undated\n**Status:** active\n```md\n'
           + ''.join(f'### Example {number}\n' for number in range(6)) + '```\n')
TASK = ('---\nstatus: open\nupdated_at: 2020-01-01\n---\n```yaml\n# Example heading\nstatus: done\n```\n\n'
        '    # Example heading\n    status: done\n\n# Real task\n')
SEPARATORS = ('\n', '\r', '\r\n', '\x85', '\u2028', '\u2029', '\v', '\f', '\x1c', '\x1d', '\x1e')
HEADER_LIMIT = 1024 * 1024


class InstalledCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = ScratchDirectory(prefix='v3-triage-installed-')
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        cls.vault, cls.state, cls.env = root / 'vault', root / 'state', isolated_env(root / 'home')
        cls.companion = cls.vault / 'Personal Echo'
        cls.companion.mkdir(parents=True)
        for name, text in (('Core.md', '# Identity\n'), ('Threads.md', THREADS),
                           ('Kurallar.md', '- Şifre\n- ılık\n'),
                           ('Last-Session.md', '## 2026-11-10 12:30 · İstanbul\n')):
            (cls.companion / name).write_text(text, encoding='utf-8')
        result = install(cls.vault, cls.state, cls.env)
        if result.returncode:
            raise AssertionError(result.stderr.decode('utf-8', errors='replace'))

    def put(self, path, content):
        """Write a file for this test only."""
        before = path.read_bytes() if path.exists() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode('utf-8'))
        self.addCleanup(path.unlink if before is None else lambda: path.write_bytes(before))
        return path

    @contextlib.contextmanager
    def unchanged(self):
        def files():
            times = {path: path.stat().st_mtime_ns for path in self.vault.rglob('*.md')}
            return snapshot(self.vault), snapshot(self.state), times
        before = files()
        yield
        self.assertEqual(files(), before)

    def triage(self, *options, process=False):
        run = run_python if process else run_here
        result = as_text(run(self.vault / 'beyin.py', ['triage', *options], self.vault, self.env))
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout if '--human' in options else json.loads(result.stdout)


class InstalledTriageTest(InstalledCase):
    def test_every_report_form_of_a_healthy_vault_and_no_write(self):
        self.put(self.vault / 'tasks/open-task.md', TASK)
        with self.unchanged():  # the very first run
            first = self.triage('--stale-days', '7', process=True)
        with self.unchanged():
            as_json = self.triage('--json', '--stale-days', '7')
            human = self.triage('--human', process=True)
        for report in (first, as_json):
            self.assertLessEqual({'inbox', 'tasks', 'digest', 'companion', 'threads', 'recommendations'}, set(report))
            self.assertEqual((report['schema'], report['threads']['stale_days_threshold']), (1, 7))
            self.assertEqual([report['threads'][key] for key in ('open_count', 'stale_count', 'undated_count')],
                             [2, 1, 1])
            self.assertEqual(report['companion'], {'rules_count': 2, 'active_threads': 2, 'active_presence': 0,
                                                   'last_session': '2026-11-10 12:30'})
            self.assertEqual((report['tasks']['open_count'], report['tasks']['stale_count']), (1, 1))
            self.assertEqual(report['tasks']['stale_tasks'][0]['title'], 'Real task')
        for line in ('=== Ikinci Beyin Sindirim ve Durum Raporu (Triage) ===', '[Acik Konular / Threads]', 'Undated',
                     'Acik is parcaciklari: 2 thread', 'Acik gorev: 1, Hareketsiz: 1',
                     'tasks/open-task.md: Real task'):
            self.assertIn(line, human)
        for output in (json.dumps([first, as_json]), human):
            # Six headings in the example would be enough to recommend a compaction.
            self.assertNotIn('companion-compact', output)
            self.assertNotIn('Example', output)

    def test_bullet_topics_and_their_dates(self):
        self.put(self.companion / 'Threads.md',
                 '# Threads\n## Active Threads\n- [ ] Old topic 2020-01-01\n'
                 '1. [x] Finished topic 2099-01-01\n  Finished detail 2099-01-02\n'
                 '## Kapalı konular\n- Closed topic 2099-01-03\n'
                 '## Open topics\nSection reviewed 2099-01-04\n2. [ ] Other topic 2020-01-02\n')
        report = self.triage()
        self.assertEqual((report['companion']['active_threads'], report['threads']['open_count']), (2, 2))
        self.assertEqual([row['last_date'] for row in report['threads']['stale_threads']], ['2020-01-01', '2020-01-02'])

    def test_a_broken_import_is_an_error_not_a_healthy_inbox(self):
        original = builtins.__import__

        def checked(name, globals=None, locals=None, fromlist=(), level=0):
            if name == 'beyin_v3_hygiene' and (globals or {}).get('__name__') == 'beyin_v3_triage':
                raise ModuleNotFoundError("No module named 'beyin_v3_hygiene'", name=name)
            return original(name, globals, locals, fromlist, level)
        with mock.patch.object(builtins, '__import__', checked):
            result = as_text(beyin_here(self.vault, self.env, '--state', self.state, 'triage'))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn('inbox', result.stdout)
        error = json.loads(result.stderr)
        self.assertEqual(error['error'], 'ModuleNotFoundError')
        self.assertIn('beyin_v3_hygiene', error['message'])

    def test_private_and_unreadable_metadata_never_reaches_the_output(self):
        # Yesterday in UTC is inside the seven days in every local zone: age never hides a private note.
        date = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()

        def header(**metadata):
            return '---\n' + json.dumps(dict(metadata, updated_at=date)) + '\n---\n'
        visible = {
            'public': header(title='CANARY-PUBLIC', visibility='internal') + 'Public body.\n',
            'default': header(title='CANARY-DEFAULT') + 'Default body.\n',
            'long-body': '---\nvisibility: public\n---\n# CANARY-LONG-BODY\n' + 'x' * (HEADER_LIMIT + 100),
            'plain': '# CANARY-PLAIN\n' + 'x' * (HEADER_LIMIT + 100)}
        private = header(visibility='private')
        hidden = {
            'private': private, 'bom': '\ufeff' + private,
            'long': header(title='CANARY-HIDDEN', filler='x' * 5000, visibility='private'),
            'unterminated': private.removesuffix('---\n'),
            'malformed': '---\n{"visibility": "private", broken}\n---\n',
            'deep': '---\n{"visibility": "private", "nested": ' + '[' * 30000 + '0' + ']' * 30000 + '}\n---\n',
            'near-limit': '---\n' + json.dumps({'pad': 'x' * (HEADER_LIMIT - 100), 'visibility': 'private'})
                          + '\n---\n',
            'over-limit': '---\n' + json.dumps({'pad': 'x' * HEADER_LIMIT, 'visibility': 'public'}) + '\n---\n',
            'secret': '---\nvisibility: secret\n---\n', 'restricted': header(visibility='restricted'),
            'list': header(visibility=['private']), 'status': header(status='untrusted'),
            'kind': header(kind='untrusted'),
            **{f'separator-{number}': separator.join(('---', 'visibility: private', '---', ''))
               for number, separator in enumerate(SEPARATORS)}}
        for name, text in visible.items():
            self.put(self.vault / f'knowledge/{name}.md', text)
        for name, text in hidden.items():
            self.put(self.vault / f'knowledge/hidden-{name}.md', text + '# CANARY-HIDDEN\n')
        with self.unchanged():
            report, human = self.triage(process=True), self.triage('--human')
        items = {item['title']: item for item in report['digest']['items']}
        self.assertEqual({title: item['path'] for title, item in items.items()},
                         {'CANARY-' + name.upper(): f'knowledge/{name}.md' for name in visible})
        self.assertEqual(items['CANARY-PUBLIC']['date_source'], 'updated')
        self.assertGreaterEqual(items['CANARY-PUBLIC']['age_days'], 0)
        self.assertLess(items['CANARY-PUBLIC']['age_days'], 3)
        self.assertIn('yeni sayilan not: 4 ', human)
        self.assertIn('CANARY-PUBLIC', human)
        for output in (json.dumps(report), human):
            self.assertNotIn('CANARY-HIDDEN', output)
            self.assertNotIn('hidden-', output)


class IncompleteScanTest(InstalledCase):
    """What could not be read is named by its kind only, and never counted as empty."""

    def reports(self):
        return self.triage(), self.triage('--human')

    @contextlib.contextmanager
    def without_permission(self, path, mode, probe):
        allowed = path.stat().st_mode & 0o777
        path.chmod(mode)
        try:
            try:
                probe()
            except PermissionError:
                pass
            else:
                self.skipTest('Current user can read sources without permission (e.g. root)')
            yield
            self.assertEqual(path.stat().st_mode & 0o777, mode)
        finally:
            path.chmod(allowed)

    def test_invalid_inbox_settings_do_not_fall_back_to_discovery(self):
        self.put(self.vault / 'inbox/pending.md', '# Pending\n')
        for value in ('{broken SECRET-PATH', '{"folders": "bad"}'):
            with self.subTest(value=value):
                self.put(self.state / 'inbox-report.json', value)
                with self.unchanged():
                    report, human = self.reports()
                inbox = report['inbox']
                self.assertEqual((inbox['status'], inbox['reason'], inbox['attention'], inbox['folders']),
                                 ('unavailable', 'inbox_settings_invalid', True, []))
                self.assertIn('inbox-report.json', human)
                self.assertIn('Taranamadi:', human)
                self.assertNotIn('Bekleyen kaynak: 0', human)
                self.assertNotIn('SECRET-PATH', json.dumps(report) + human)

    def test_a_missing_inbox_folder_does_not_look_empty(self):
        self.put(self.vault / 'inbox/pending.md', '# Pending\n')
        self.put(self.state / 'inbox-report.json', '{"folders": ["inbox", "Missing Captures"]}')
        with self.unchanged():
            report, human = self.reports()
        self.assertEqual((report['inbox']['status'], report['inbox']['count']), ('partial', 1))
        self.assertEqual(report['inbox']['folders'][1]['error'], 'not_found')
        self.assertIn('not_found', human)
        self.assertNotIn('Missing Captures: 0 not', human)
        self.assertIn('(eksik tarama)', human)

    @unittest.skipUnless(os.name == 'posix', 'POSIX directory permission fixture')
    def test_an_unreadable_inbox_folder(self):
        note = self.put(self.vault / 'inbox/pending.md', '# Pending\n')
        inbox = note.parent
        with self.unchanged(), self.without_permission(inbox, 0, lambda: list(inbox.iterdir())):
            report, human = self.reports()
        self.assertEqual(report['inbox']['status'], 'partial')
        self.assertEqual(report['inbox']['folders'][0]['error'], 'PermissionError')
        self.assertIn('PermissionError', human)
        self.assertNotIn('inbox: 0 not', human)
        self.assertIn('(eksik tarama)', human)
        self.assertEqual(note.read_text(encoding='utf-8'), '# Pending\n')

    @unittest.skipUnless(os.name == 'posix', 'POSIX permission fixture')
    def test_unreadable_companion_files(self):
        for name, label in (('Kurallar.md', 'Kurallar'), ('Threads.md', 'Acik is parcaciklari'),
                            ('Last-Session.md', 'Son oturum')):
            source = self.companion / name
            with self.subTest(name=name), self.unchanged(), \
                    self.without_permission(source, 0, source.read_bytes):
                report, human = self.reports()
                self.assertEqual((report['companion']['status'], report['companion']['unreadable_sources']),
                                 ('partial', [name]))
                self.assertIn('Eslikci taramasi eksik', human)
                self.assertIn(label + ': taranamadi', human)

    @unittest.skipUnless(os.name == 'posix', 'POSIX permission fixture')
    def test_unreadable_task_file_and_folders(self):
        self.put(self.vault / 'tasks/readable.md', TASK)
        blocked = self.put(self.vault / 'tasks/blocked/hidden.md', TASK)
        for target, mode, expected in ((blocked, 0, 1), (blocked.parent, 0, 1), (blocked.parent.parent, 0o400, 0)):
            with self.subTest(target=target.name), self.unchanged(), \
                    self.without_permission(target, mode, blocked.read_bytes):
                report, human = self.reports()
                tasks = report['tasks']
                self.assertEqual((tasks['status'], tasks['reason'], tasks['errors']),
                                 ('partial', 'task_scan_incomplete', ['PermissionError']))
                self.assertEqual((tasks['open_count'], tasks['stale_count']), (expected, expected))
                self.assertNotIn('blocked', json.dumps(tasks))
                self.assertIn('Gorev taramasi eksik', ' '.join(report['recommendations']))
                self.assertIn('Gorev taramasi eksik', human)
                self.assertIn(f'Taranabilen acik gorev: {expected}', human)


class ReviewTest(unittest.TestCase):
    """Notes whose review_at has come: informational, checked against the source on each run."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-triage-review-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault, self.state, self.env = root / 'vault', root / 'state', isolated_env(root / 'home')
        (self.vault / 'notes').mkdir(parents=True)

    def note(self, name, review_at='2020-01-01', **metadata):
        path = self.vault / 'notes' / (name + '.md')
        path.write_text('---\n' + json.dumps(dict(id=name, review_at=review_at, **metadata))
                        + '\n---\nSynthetic idea.\n', encoding='utf-8')
        return path

    def cli(self, *args, installed=False):
        """The installed command, or the engine on a vault without an installation."""
        script, place = ((self.vault / 'beyin.py', ()) if installed else
                         (ROOT / 'scripts/beyin_v3.py', ('--vault', self.vault, '--state', self.state)))
        result = as_text(run_here(script, [*place, *args], self.vault, self.env))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout if '--human' in args else json.loads(result.stdout)

    def test_a_due_review_is_visible_and_fresh_privacy_gates_apply(self):
        self.note('old')
        self.note('private-canary', visibility='private')
        self.note('untrusted-canary', trust='untrusted')
        self.note('retired-canary', status='archived')
        self.note('superseded-canary')
        self.note('replacement', supersedes=['[[superseded-canary]]'])
        stale = self.note('stale-canary')
        self.cli('sync')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        stale.write_text(stale.read_text(encoding='utf-8').replace('Synthetic idea.', 'Changed private detail.'),
                         encoding='utf-8')
        before = snapshot(self.vault)
        for use_installed in (False, True):
            with self.subTest(installed=use_installed):
                report = self.cli('triage', installed=use_installed)
                review = report['review']
                self.assertEqual([row['source'] for row in review['due']], ['notes/old.md', 'notes/replacement.md'])
                self.assertEqual((review['due_count'], review['stale_count']), (2, 1))
                self.assertTrue(any('review_at' in item for item in report['recommendations']))
                # Only the review section; the digest has rules of its own.
                self.assertNotIn('canary', json.dumps(review))
        human = self.cli('triage', '--human', installed=True)
        self.assertIn('[Yeniden Bakilacak Notlar]', human)
        self.assertIn('notes/old.md', human)
        self.assertEqual(snapshot(self.vault), before)

    def test_review_bounds_and_invalid_dates(self):
        self.cli('sync')
        report = self.cli('triage')
        self.assertEqual(report['review']['due_count'], 0)
        self.assertFalse(any('review_at' in item for item in report['recommendations']))
        for number in range(25):
            self.note(f'due-{number:02}')
        self.note('future', '2999-01-01')
        self.note('invalid', 'not-a-date')
        self.cli('sync')
        review = self.cli('triage')['review']
        self.assertEqual((review['due_count'], len(review['due']), review['truncated']), (25, 20, True))
        self.assertEqual((review['invalid_count'], review['invalid'][0]['source']), (1, 'notes/invalid.md'))
        self.assertEqual(review['stale_count'], 0)


if __name__ == '__main__':
    unittest.main()
