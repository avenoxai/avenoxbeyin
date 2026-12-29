"""#1206. Local-only rules must hold for every request, including cache hits and explicit reviews."""
import runpy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_jev_test import AdvisorVault, advisor, client, runtime
from beyin_v3_memory_assessment import assess_memory
from v3_package_helpers import ROOT, isolated_env, run_python

POLICY = '.beyin-remote.json'
TEXT = 'Quartz project prefers short notes.'
AUTO_QUERY = 'what were the quartz deploy steps when the site server pulls'
AUTO_TEXT = 'Quartz deploy steps: push to main, the site server pulls.'
MARKER = 'MARKERLOCALONLY'  # appears only in local-only note bodies


class RemotePolicyTest(AdvisorVault):
    def setUp(self):
        super().setUp()
        self.note('open', 'Acik/open.md')
        self.hidden = self.note('hidden', 'Yerel/hidden.md', TEXT + ' ' + MARKER + ' hidden.')

    def note(self, ident, source, text=None, **extra):
        # Distinct bodies: identical notes would be collapsed before any request.
        text = text or TEXT + ' Synthetic note ' + ident + '.'
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, title=ident, text=text, source=source,
                                      project=extra.pop('project', 'quartz'), **extra))

    def policy(self, value):
        raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        (self.vault / POLICY).write_text(raw, encoding='utf-8')

    def status(self):
        return advisor.remote_policy_status(self.vault)

    def config(self, mode='shadow', features=('auto_context',)):
        client.set_mode(self.state, mode, enable=list(features))

    def transport(self, url, body, key, timeout):
        self.calls.append(body)
        return {'answers': {name: (dict(type='score', score=2) if question['type'] == 'score'
                                    else dict(type='noul', noul=0.9))
                            for name, question in body['questions'].items()}}

    def refuse(self, url, body, key, timeout):
        self.calls.append(body)
        raise AssertionError('no remote request expected')

    def manual(self, transport=None):
        return advisor.advise_context(self.store, 'short notes', project='quartz',
                                      transport=transport or self.transport)

    def turn(self):
        return self.store.context_for('claude', AUTO_QUERY, project='quartz', strict=True)

    def per_turn(self, transport=None):
        return self.auto(AUTO_QUERY, self.turn(), transport, project='quartz')

    def explicit(self, record, quote=TEXT):
        """The diagnostics of jev-review, jev-answer and jev-memory about this source, with no request allowed."""
        evidence = [dict(record_id=record['id'], source_sha256=record['source_sha256'], quote=quote)]
        proposal = dict(status='proposed', project='quartz', claim='Use short notes for Quartz.', evidence=evidence)
        claims = [dict(text='Use short notes for Quartz.', citations=evidence)]
        options = dict(project='quartz', transport=self.refuse)
        return [advisor.review_candidate(self.store, proposal, **options)['jev']['diagnostics'],
                advisor.verify_answer(self.store, claims, **options)['claims'][0]['diagnostics'],
                assess_memory(self.store, proposal, **options)['diagnostics']]

    def assert_only_sent(self, *idents):
        self.manual()
        self.assertEqual(self.sent_ids(), set(idents))

    def assert_blocked(self):
        """The policy file is unusable: no request, and status and result say why."""
        result = self.manual(self.refuse)
        self.assertFalse(self.calls)
        self.assertTrue(result['jev']['degraded'])
        self.assertEqual(result['jev']['diagnostics'], ['remote_policy_invalid'])
        self.assertEqual(self.status()['status'], 'error')
        return result

    def test_manual_context_never_sends_a_listed_folder_but_keeps_it_local(self):
        self.config()
        first = self.manual()
        self.assertEqual(self.sent_ids(), {'open', 'hidden'})
        self.assertIn('hidden', first['jev']['scores'])
        self.assertIn(MARKER, self.sent())
        self.assertEqual(len(self.calls), 1)
        self.calls.clear()
        self.policy({'local_only_folders': ['Yerel']})
        second = self.manual()
        self.assertFalse(second['jev']['cache_hit'])
        self.assertEqual(self.sent_ids(), {'open'})
        self.assertNotIn('hidden', second['jev']['scores'])
        # Restore the original cache key before adding new notes.
        (self.vault / POLICY).unlink()
        self.calls.clear()
        self.assertTrue(self.manual(self.refuse)['jev']['cache_hit'])
        self.assertFalse(self.calls)
        self.policy({'local_only_folders': ['Yerel']})
        self.note('later', 'Yerel/alt/later.md')  # created after the policy
        # The folder rule only narrows: a note's own permission never overrides it.
        self.note('opted-in', 'Yerel/opted-in.md', TEXT + ' ' + MARKER + ' opted in.', remote_allowed=True)
        result = self.manual()
        self.assertEqual(self.sent_ids(), {'open'})
        self.assertNotIn(MARKER, self.sent())
        self.assertNotIn('hidden', result['jev']['scores'])
        # Only remote sharing narrows: the local result still carries the note.
        self.assertIn('hidden', {r['id'] for r in result['records']})

    def test_matching_follows_project_scope_rules(self):
        # Case, NFC and folder boundary as .beyin-projects.json; files match whole paths.
        for name, path in (('nested', 'arsiv/kapali/nested.md'), ('sibling', 'arsiv/kapalixyz/sibling.md'),
                           ('prefix', 'Yerelxyz/prefix.md'), ('single', 'tek.md'), ('single-elsewhere', 'Acik/tek.md'),
                           ('accented', 'Çalışma/accented.md')):
            self.note(name, path)
        self.policy({'local_only_folders': ['yerel', 'Arsiv\\Kapali/', unicodedata.normalize('NFD', 'çalışma')],
                     'local_only_files': ['TEK.md']})
        self.config()
        self.assert_only_sent('open', 'sibling', 'prefix', 'single-elsewhere')

    def test_turkish_i_and_repeated_separators_match_in_status_and_at_send_time(self):
        self.note('upper', 'KALDIK/upper.md')
        self.note('dotted', 'İZMİR/dotted.md')
        self.note('lower', 'arşiv/lower.md')
        self.note('nested', 'Yerel/alt/nested.md')
        self.policy({'local_only_folders': ['kaldık', 'izmir', 'ARŞİV', 'Yerel//alt'],
                     'local_only_files': ['Yerel//hidden.md']})
        self.config()
        self.assert_only_sent('open')
        self.assertEqual(self.status()['missing_folders'], [])

    def test_homepage_carrying_a_listed_source_stays_local(self):
        # A workspace homepage copies fields from its dependencies; one listed dependency keeps it local.
        self.policy({'local_only_folders': ['Yerel']})
        allowed = advisor.remote_gate(self.store)
        home = dict(source='Acik/home.md', homepage_dependencies=[dict(source='Acik/open.md'),
                                                                  dict(source='yerel/hidden.md')])
        self.assertFalse(allowed(home))
        self.assertTrue(allowed(dict(home, homepage_dependencies=[dict(source='Acik/open.md')])))

    def test_session_logs_never_leave_on_any_path(self):
        # JEV.md promises it for every path; search used to drop daily/ only from strict matches.
        text = 'Use short notes for Quartz. Quartz deploy steps: the site server pulls. LOGTEXT'
        logs = [self.note('log', 'daily/2026-01-01.md', text + ' a'),
                self.note('log-v3', 'daily/v3/2026-01-02.md', text + ' b')]
        self.note('dailyplan', 'daily-plan/open.md', 'Quartz project prefers short notes in daily plans.')
        (self.state / 'retrieval.json').write_text(json.dumps({'strict_keep': ['daily/']}), encoding='utf-8')
        for policy in (None, {'local_only_folders': ['Baska']}):
            with self.subTest(policy=policy):
                if policy:
                    self.policy(policy)
                self.config()
                self.calls.clear()
                manual = self.manual()
                self.assertIn('dailyplan', self.sent_ids())
                self.assertIn('log', {r['id'] for r in manual['records']})  # still a local result
                self.assertIn('log', {r['id'] for r in self.turn()['records']})
                self.per_turn()
                for log in logs:
                    self.assertEqual(self.explicit(log, text), [['source_local_only']] * 3)
                self.assertNotIn('LOGTEXT', self.sent())
        self.assertFalse(advisor.advisor_gate(self.store)(dict(source='../disari.md')))  # with a policy, as before
        (self.vault / POLICY).unlink()
        allowed = advisor.advisor_gate(self.store)
        page = dict(source='Acik/home.md', homepage_dependencies=[dict(source='daily/2026-01-01.md')])
        self.assertFalse(allowed(page))
        for source, expected in (('Daily/x.md', False), ('Acik/daily/x.md', True), ('daily.md', True),
                                 ('../disari.md', True)):
            with self.subTest(source=source):
                self.assertEqual(allowed(dict(source=source)), expected)

    @unittest.skipUnless(os.name == 'posix', 'directory links need a privilege on Windows')
    def test_a_link_to_the_session_logs_stays_local(self):
        self.note('log', 'daily/2026-01-01.md')
        (self.vault / 'Takma').symlink_to(self.vault / 'daily', target_is_directory=True)
        self.assertFalse(advisor.advisor_gate(self.store)(dict(source='Takma/2026-01-01.md')))

    def test_policy_never_widens_existing_gates(self):
        self.note('private', 'Acik/private.md', visibility='private')
        self.note('flagged', 'Acik/flagged.md', remote_allowed=False)
        self.note('sensitive', 'Acik/sensitive.md', sensitivity='sensitive')
        self.policy({'local_only_folders': [], 'local_only_files': []})
        self.config()
        self.assert_only_sent('open', 'hidden')

    def test_auto_context_never_sends_a_listed_folder(self):
        self.note('deploy', 'Acik/deploy.md', AUTO_TEXT)
        self.note('deploy-private', 'Yerel/deploy.md', 'Quartz site deploy steps: the server pulls main after a push. ' + MARKER)
        self.note('loose-private', 'Yerel/loose.md', 'Undo a release: revert the commit, then deploy again. ' + MARKER)
        self.config('on')
        self.per_turn()
        self.assertIn('deploy-private', self.sent_titles())
        self.assertIn(MARKER, self.sent())
        # The earlier answer stays cached: the narrower card set is a new request, never that answer.
        self.calls.clear()
        self.policy({'local_only_folders': ['Yerel']})
        self.note('deploy-new', 'Yerel/new/deploy.md', 'Quartz site deploy: the server pulls main at night.')
        result = self.per_turn()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.sent_titles() - {'open'}, {'deploy'})
        self.assertNotIn(MARKER, self.sent())
        # A local-only strict match is still delivered locally.
        self.assertIn('deploy-private', {r['id'] for r in result['records']})

    def test_note_moved_into_a_listed_folder_before_sync_is_not_sent(self):
        self.note('moved', 'Acik/moved.md', AUTO_TEXT + ' MARKERMOVED')
        self.policy({'local_only_folders': ['Yerel']})
        self.config('on', features=('context', 'auto_context'))
        # The index still names the old, open path; the file now lives in the listed folder.
        (self.vault / 'Acik/moved.md').rename(self.vault / 'Yerel/moved.md')
        self.manual()
        self.per_turn()
        self.assertTrue(self.calls)
        self.assertNotIn('MARKERMOVED', self.sent())

    def test_review_answer_and_memory_refuse_a_listed_source(self):
        self.config('on')
        # Positive control: without the policy each of the three requests carries the source.
        self.explicit(self.hidden)
        self.assertEqual([MARKER in json.dumps(body) for body in self.calls], [True] * 3)
        self.calls.clear()
        self.policy({'local_only_files': ['Yerel/hidden.md']})
        self.assertEqual(self.explicit(self.hidden), [['source_local_only']] * 3)
        self.assertFalse(self.calls)

    INVALID = (
        '{"local_only_folders": ["Yerel"]',           # not JSON
        '["Yerel"]',                                  # not an object
        '{"local_only_folders": "Yerel"}',            # not a list
        '{"local_only_folders": [1]}',                # not a path
        '{"folders": ["Yerel"]}',                     # unknown key
        '{"local_only_folders": ["Yerel"], "local_only_files": ["../disari.md"]}',  # escapes the vault
        '{"local_only_folders": ["/Yerel"]}',         # absolute
        '{"local_only_folders": ["."]}',              # the whole vault is not a folder rule
        '{"local_only_folders": ["Yerel/*"]}',        # a pattern would match nothing as a literal path
        '{"local_only_files": ["Yerel/hidden.m?"]}',  # same for ?
        '{"local_only_folders": ["Yerel"], "local_only_folders": []}',  # duplicate key
        '{"local_only_files": [' + ', '.join(['"a.md"'] * 15000) + ']}',  # over 64 KB
        '{"local_only_folders":' + '[' * 1500 + '0' + ']' * 1500 + '}',
        r'{"local_only_folders": ["Yerel\u0000"]}',
        r'{"local_only_files": ["Yerel/hidden\ud800.md"]}',
    )

    def test_unusable_policy_makes_no_remote_request_on_any_path(self):
        open_note = self.note('deploy', 'Acik/deploy.md', TEXT + ' ' + AUTO_TEXT)
        self.config('on')
        local = self.store.retrieve('short notes', project='quartz')
        for raw in self.INVALID:
            with self.subTest(policy=raw[:80]):
                self.policy(raw)
                self.assertEqual(self.assert_blocked()['records'], local['records'])
                self.assertEqual(self.per_turn(self.refuse), self.turn())
                self.assertEqual(self.explicit(open_note), [['remote_policy_invalid']] * 3)
                self.assertFalse(self.calls)
        self.assertIn('skipped_remote_policy', (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8'))

    def test_redirected_or_unreadable_policy_fails_closed(self):
        self.config()
        path = self.vault / POLICY
        path.mkdir()
        self.assert_blocked()
        path.rmdir()
        target = self.vault / 'policy-target.json'
        target.write_text('{"local_only_folders": []}', encoding='utf-8')
        try:
            path.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assert_blocked()

    def test_directory_link_into_a_listed_folder_is_not_sent(self):
        try:
            (self.vault / 'Takma').symlink_to(self.vault / 'Yerel', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.note('linked', 'Takma/linked.md', TEXT + ' ' + MARKER + ' linked.')
        self.policy({'local_only_folders': ['Yerel']})
        self.config()
        self.assert_only_sent('open')
        self.assertNotIn(MARKER, self.sent())
        self.policy({'local_only_files': ['Yerel/linked.md']})
        self.calls.clear()
        self.assert_only_sent('open', 'hidden')

    def test_policy_changed_while_read_is_invalid(self):
        self.policy({'local_only_folders': []})
        real_fstat = os.fstat
        seen = []

        def later_fstat(fd):
            result = real_fstat(fd)
            seen.append(result)
            if len(seen) == 1:
                return result
            # The second look at the same handle sees a newer write.
            return SimpleNamespace(st_mode=result.st_mode, st_size=result.st_size,
                                   st_mtime_ns=result.st_mtime_ns + 1)
        for change in (patch.object(advisor.os, 'fstat', later_fstat),
                       patch.object(advisor.os.path, 'samestat', return_value=False)):
            with change:
                status = self.status()
            self.assertEqual((status['status'], status.get('error')),
                             ('error', 'remote policy file changed while it was read'))
        self.assertEqual(self.status()['status'], 'ok')

    def test_unreadable_policy_is_invalid_not_absent(self):
        self.policy({'local_only_folders': []})
        self.config()
        real_open = os.open

        def refused(path, *args, **kwargs):
            if str(path).endswith(POLICY):
                raise PermissionError(13, 'synthetic', str(path))
            return real_open(path, *args, **kwargs)
        with patch.object(advisor.os, 'open', refused):
            self.assert_blocked()

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX FIFO')
    def test_fifo_policy_is_rejected_without_blocking(self):
        os.mkfifo(self.vault / POLICY)
        self.config()
        self.assert_blocked()

    def test_jev_off_never_reads_the_policy(self):
        self.policy('{not json')
        local = self.store.retrieve('short notes', project='quartz')
        with patch.object(advisor, 'read_remote_policy', side_effect=AssertionError('read')) as reader:
            result = self.manual(self.refuse)
            self.per_turn(self.refuse)
            self.explicit(self.hidden)
        reader.assert_not_called()
        self.assertFalse(self.calls)
        self.assertEqual((result['records'], result['jev']['mode']), (local['records'], 'off'))


class PolicyStatusTest(unittest.TestCase):
    """`jev status` and doctor name the entries that keep nothing local; that is a warning, never a block."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.root / 'vault'
        for source in ('Notlar/Taslak v2.md', 'Kartal/brief.md', 'Acik/open.md', 'Kök.md'):
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('Synthetic note.', encoding='utf-8')
        self.env = isolated_env(self.root / 'home')

    policy = RemotePolicyTest.policy
    status = RemotePolicyTest.status

    def cli(self, *arguments, runner=run_here):
        output = runner(ROOT / 'scripts/beyin_v3.py',
                        ['--vault', self.vault, '--state', self.root / 'state', *arguments], ROOT, self.env)
        self.assertEqual(output.returncode, 0, output.stderr)
        return json.loads(output.stdout)

    def human(self, status):
        render = runpy.run_path(str(ROOT / 'scripts/beyin_entry.py'))['human_result']
        return render(status, 'jev')

    def test_cli_status_and_doctor_show_the_policy(self):
        self.cli('jev', 'shadow')
        # A renamed note and a folder written as a file entry, next to two entries that do match.
        self.policy({'local_only_folders': ['Yerell'],
                     'local_only_files': ['Notlar/Taslak.md', 'Kartal', 'acik/OPEN.md', 'kök.md']})
        status = self.cli('jev', 'status', runner=run_python)
        expected = {'status': 'ok', 'local_only_folders': ['Yerell'],
                    'local_only_files': ['Notlar/Taslak.md', 'Kartal', 'acik/OPEN.md', 'kök.md'],
                    'missing_folders': ['Yerell'], 'missing_files': ['Notlar/Taslak.md', 'Kartal'],
                    'files_naming_folders': ['Kartal']}
        self.assertEqual(status['remote_policy'], expected)
        self.assertEqual(self.cli('doctor', runner=run_python)['jev']['remote_policy'], expected)
        self.assertIn('Yalnız yerelde kalan (.beyin-remote.json): 1 klasör, 4 dosya; bulunamayan: 3',
                      self.human(status))
        self.policy({'local_only_folders': 'Yerel'})
        status = self.cli('jev', 'status')
        self.assertEqual((status['remote_policy']['status'], status['remote_policy']['remote_requests']),
                         ('error', 'blocked'))
        self.assertEqual(self.cli('doctor')['jev']['remote_policy']['status'], 'error')
        self.assertIn('(.beyin-remote.json) geçersiz', self.human(status))
        (self.vault / POLICY).unlink()
        self.assertNotIn('remote_policy', self.cli('doctor')['jev'])
        self.assertNotIn('remote_policy', self.cli('jev', 'status'))
        self.assertEqual(self.status(), {'status': 'absent'})

    def test_entries_match_a_file_as_at_send_time(self):
        # Case, Turkish i, NFD spelling and backslashes name the same note; `x.md/y.md` walks through a file.
        nfd = unicodedata.normalize('NFD', 'Kök.md')
        for files, missing, folders in (
                (['NOTLAR/taslak V2.md', 'kartal\\BRİEF.md', nfd], [], []),
                (['Notlar/Taslak v2.md/x.md', 'Notlar', 'Yok/x.md'],
                 ['Notlar/Taslak v2.md/x.md', 'Notlar', 'Yok/x.md'], ['Notlar'])):
            with self.subTest(files=files):
                self.policy({'local_only_files': files, 'local_only_folders': ['Acik']})
                status = self.status()
                self.assertEqual((status['missing_files'], status['files_naming_folders'], status['missing_folders']),
                                 (missing, folders, []))
        self.policy({'local_only_files': ['Kök.md']})
        self.assertIn('0 klasör, 1 dosya.', self.human(dict(remote_policy=self.status())))
        self.policy({'local_only_files': ['Yok.md']})
        self.assertIn('bulunamayan: 1', self.human(dict(remote_policy=self.status())))

    def test_an_entry_written_through_a_link_is_missing(self):
        # Sync never indexes a note under a link spelling and the gate does not resolve entries,
        # so an entry through a folder link or naming a file link keeps nothing local.
        try:
            os.symlink('Notlar', self.vault / 'Takma', target_is_directory=True)
            os.symlink('Kök.md', self.vault / 'kisayol.md')
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        self.policy({'local_only_files': ['Takma/Taslak v2.md', 'kisayol.md', 'Takma', 'Notlar/Taslak v2.md']})
        self.cli('sync')
        self.cli('jev', 'shadow')
        policy = self.cli('jev', 'status')['remote_policy']
        self.assertEqual(policy['status'], 'ok')
        self.assertEqual(policy['missing_files'], ['Takma/Taslak v2.md', 'kisayol.md', 'Takma'])
        self.assertEqual(policy['files_naming_folders'], [])
        # The gate agrees: none of the link spellings keeps a note local, the real path does.
        store = runtime.MemoryStore(self.root / 'state', self.vault)
        self.addCleanup(store.close)
        records = {record['source']: record for record in store._records()}
        self.assertNotIn('Takma/Taslak v2.md', records)
        self.assertNotIn('kisayol.md', records)
        gate = advisor.remote_gate(store)
        self.assertFalse(gate(records['Notlar/Taslak v2.md']))
        self.assertTrue(gate(records['Kök.md']))

    def test_a_folder_entry_naming_a_link_or_junction_is_missing(self):
        target, link = self.vault / 'Notlar', self.vault / 'Takma'
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            self.addCleanup(link.rmdir)
        else:
            try:
                os.symlink('Notlar', link, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest('symlinks unavailable: ' + str(exc))
        self.policy({'local_only_folders': ['Takma', 'Notlar', 'Kök.md']})
        self.cli('sync')
        self.cli('jev', 'shadow')
        self.assertEqual(self.cli('jev', 'status')['remote_policy']['missing_folders'], ['Takma', 'Kök.md'])
        self.assertEqual(self.cli('doctor')['jev']['remote_policy']['missing_folders'], ['Takma', 'Kök.md'])
        self.policy({'local_only_folders': ['Takma']})
        self.assertEqual(self.status()['missing_folders'], ['Takma'])
        store = runtime.MemoryStore(self.root / 'state', self.vault)
        self.addCleanup(store.close)
        records = {record['source']: record for record in store._records()}
        self.assertTrue(advisor.remote_gate(store)(records['Notlar/Taslak v2.md']))


if __name__ == '__main__':
    unittest.main()
