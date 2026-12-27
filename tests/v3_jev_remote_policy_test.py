"""Vault-root .beyin-remote.json (#1206): local-only folders and files for every remote advisor path.

Synthetic vaults and offline transports only. The policy narrows what may be sent; it never
widens remote_allowed() and an unusable file stops every remote request.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unicodedata
import unittest
from unittest.mock import patch

from v3_package_helpers import isolated_env, run_python, unhurried_advisor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
from beyin_v3_memory_assessment import assess_memory

POLICY = '.beyin-remote.json'
TEXT = 'Quartz project prefers short notes.'
AUTO_QUERY = 'what were the quartz deploy steps when the site server pulls'
AUTO_TEXT = 'Quartz deploy steps: push to main, the site server pulls.'
MARKER = 'MARKERLOCALONLY'  # appears only in local-only note bodies


class RemotePolicyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(root / 'state', self.vault)
        self.state = self.store.state_dir
        self.calls = []
        self.env = patch.dict(os.environ, {'TYPESAFE_API_KEY': 'synthetic'}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        unhurried_advisor(self, advisor)
        self.note('open', 'Acik/open.md')
        self.note('hidden', 'Yerel/hidden.md', TEXT + ' ' + MARKER + ' hidden.')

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

    def config(self, mode='shadow', features=('auto_context',)):
        client.set_mode(self.state, mode, enable=list(features))

    # Offline transports: every request body is kept, nothing leaves the process.
    def score_transport(self, url, body, key, timeout):
        self.calls.append(body)
        return {'answers': {q: {'type': 'score', 'score': 2} for q in body['questions']}}

    def auto_transport(self, url, body, key, timeout):
        self.calls.append(body)
        return {'answers': {q: {'type': 'noul', 'noul': 0.9} for q in body['questions']}}

    def refuse(self, url, body, key, timeout):
        self.calls.append(body)
        raise AssertionError('no remote request expected')

    def sent_ids(self):
        return {c['id'] for body in self.calls for c in body['state'].get('candidates', [])}

    def payload(self):
        """Everything the offline transport received, as one string."""
        return json.dumps(self.calls, ensure_ascii=False)

    def sent_titles(self):
        return {n['title'] for body in self.calls for n in body['state'].get('notes', {}).values()}

    def manual(self, transport=None):
        return advisor.advise_context(self.store, 'short notes', project='quartz',
                                      transport=transport or self.score_transport)

    def auto(self, transport=None):
        context = self.store.context_for('claude', AUTO_QUERY, project='quartz', strict=True)
        return advisor.auto_context(self.store, 'claude', AUTO_QUERY, context, budget_chars=6000,
                                    project='quartz', transport=transport or self.auto_transport)

    def evidence(self, record):
        return [dict(record_id=record['id'], source_sha256=record['source_sha256'], quote=TEXT)]

    def proposal(self, record):
        return dict(status='proposed', project='quartz', claim='Use short notes for Quartz.',
                    evidence=self.evidence(record))

    # --- manual context --jev -------------------------------------------------------------

    def test_absent_policy_keeps_todays_behaviour(self):
        self.config()
        self.manual()
        self.assertEqual(self.sent_ids(), {'open', 'hidden'})
        self.assertIn(MARKER, self.payload())

    def test_manual_context_never_sends_a_listed_folder_but_keeps_it_local(self):
        self.policy({'local_only_folders': ['Yerel']})
        self.config()
        result = self.manual()
        self.assertEqual(self.sent_ids(), {'open'})
        self.assertNotIn(MARKER, self.payload())
        self.assertNotIn('hidden', result['jev']['scores'])
        # Only remote sharing narrows: the local result still carries the note.
        self.assertIn('hidden', {r['id'] for r in result['records']})

    def test_matching_follows_project_scope_rules(self):
        # Case, NFC and folder boundary as .beyin-projects.json; files match whole paths.
        self.note('nested', 'arsiv/kapali/nested.md')
        self.note('sibling', 'arsiv/kapalixyz/sibling.md')
        self.note('prefix', 'Yerelxyz/prefix.md')
        self.note('single', 'tek.md')
        self.note('single-elsewhere', 'Acik/tek.md')
        self.note('accented', unicodedata.normalize('NFC', 'Çalışma/accented.md'))
        self.policy({'local_only_folders': ['yerel', 'Arsiv\\Kapali/', unicodedata.normalize('NFD', 'çalışma')],
                     'local_only_files': ['TEK.md']})
        self.config()
        self.manual()
        self.assertEqual(self.sent_ids(), {'open', 'sibling', 'prefix', 'single-elsewhere'})

    def test_turkish_dotted_and_dotless_i_match_like_any_other_case(self):
        # str.casefold keeps ı and İ apart from i: a `kaldık` rule used to send `KALDIK/`.
        self.note('upper', 'KALDIK/upper.md', TEXT + ' ' + MARKER + ' upper.')
        self.note('dotted', 'İZMİR/dotted.md', TEXT + ' ' + MARKER + ' dotted.')
        self.note('lower', 'arşiv/lower.md', TEXT + ' ' + MARKER + ' lower.')
        self.policy({'local_only_folders': ['Yerel', 'kaldık', 'izmir', 'ARŞİV']})
        self.config()
        self.manual()
        self.assertEqual(self.sent_ids(), {'open'})
        self.assertNotIn(MARKER, self.payload())
        self.assertEqual(advisor.remote_policy_status(self.vault)['missing_folders'], [])

    def test_note_level_remote_allowed_true_never_overrides_a_listed_folder(self):
        # Characterization: the folder rule only narrows, so the note stays local.
        self.note('opted-in', 'Yerel/opted-in.md', TEXT + ' ' + MARKER + ' opted in.', remote_allowed=True)
        self.policy({'local_only_folders': ['Yerel']})
        self.config()
        self.manual()
        self.assertEqual(self.sent_ids(), {'open'})
        self.assertNotIn(MARKER, self.payload())

    def test_note_created_after_the_policy_is_covered(self):
        self.policy({'local_only_folders': ['Yerel']})
        self.config()
        self.note('later', 'Yerel/alt/later.md')
        self.manual()
        self.assertEqual(self.sent_ids(), {'open'})

    def test_repeated_separators_match_the_same_vault_path(self):
        self.note('nested', 'Yerel/alt/nested.md')
        self.policy({'local_only_folders': ['Yerel//alt'], 'local_only_files': ['Yerel//hidden.md']})
        self.config()
        self.manual()
        self.assertEqual(self.sent_ids(), {'open'})
        self.assertEqual(advisor.remote_policy_status(self.vault)['missing_folders'], [])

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
        text = 'Use short notes for Quartz. Quartz deploy steps: the site server pulls. ' + MARKER
        logs = [self.note('log', 'daily/2026-01-01.md', text + ' a'), self.note('log-v3', 'daily/v3/2026-01-02.md', text + ' b')]
        self.note('dailyplan', 'daily-plan/open.md', 'Quartz project prefers short notes in daily plans.')
        (self.state / 'retrieval.json').write_text(json.dumps({'strict_keep': ['daily/']}), encoding='utf-8')
        for policy in (None, {'local_only_folders': ['Baska']}):
            with self.subTest(policy=policy):
                if policy:
                    self.policy(policy)
                self.config('shadow')
                self.calls.clear()
                manual = self.manual()
                self.assertIn('dailyplan', self.sent_ids())
                self.assertIn('log', {r['id'] for r in manual['records']})  # still a local result
                self.assertIn('log', {r['id'] for r in self.store.context_for(
                    'claude', AUTO_QUERY, project='quartz', strict=True)['records']})
                self.auto()
                for log in logs:
                    proposal = dict(self.proposal(log), evidence=[dict(self.evidence(log)[0], quote=text)])
                    review = advisor.review_candidate(self.store, proposal, project='quartz', transport=self.refuse)
                    self.assertEqual(review['jev']['diagnostics'], ['source_local_only'])
                    memory = assess_memory(self.store, proposal, project='quartz', transport=self.refuse)
                    self.assertEqual(memory['diagnostics'], ['source_local_only'])
                    answer = advisor.verify_answer(self.store, [dict(text='Use short notes.', citations=proposal['evidence'])],
                                                   project='quartz', transport=self.refuse)
                    self.assertEqual(answer['claims'][0]['diagnostics'], ['source_local_only'])
                self.assertNotIn('MARKERLOCALONLY a', self.payload())
                self.assertNotIn('MARKERLOCALONLY b', self.payload())
        self.assertFalse(advisor.advisor_gate(self.store)(dict(source='../disari.md')))  # with a policy, as before
        (self.vault / POLICY).unlink()
        allowed = advisor.advisor_gate(self.store)
        page = dict(source='Acik/home.md', homepage_dependencies=[dict(source='daily/2026-01-01.md')])
        self.assertFalse(allowed(page))
        for source, expected in (('Daily/x.md', False), ('Acik/daily/x.md', True), ('daily.md', True), ('../disari.md', True)):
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
        self.manual()
        self.assertEqual(self.sent_ids(), {'open', 'hidden'})

    # --- cached requests and index rows ---------------------------------------------------

    def test_cached_request_and_indexed_rows_meet_the_same_decision(self):
        self.config()
        first = self.manual()
        self.assertIn('hidden', first['jev']['scores'])
        self.assertEqual(len(self.calls), 1)
        # The notes stay indexed (no sync) and the earlier answer stays in the request cache.
        self.policy({'local_only_folders': ['Yerel']})
        self.calls.clear()
        second = self.manual()
        self.assertFalse(second['jev']['cache_hit'])
        self.assertEqual(self.sent_ids(), {'open'})
        self.assertNotIn('hidden', second['jev']['scores'])
        # Removing the policy finds the earlier cached answer again: only the policy narrowed it.
        (self.vault / POLICY).unlink()
        self.calls.clear()
        third = self.manual(transport=self.refuse)
        self.assertTrue(third['jev']['cache_hit'])
        self.assertFalse(self.calls)

    # --- per-turn auto_context ------------------------------------------------------------

    def test_auto_context_never_sends_a_listed_folder(self):
        self.note('deploy', 'Acik/deploy.md', AUTO_TEXT)
        self.note('deploy-private', 'Yerel/deploy.md', 'Quartz site deploy steps: the server pulls main after a push. ' + MARKER)
        self.note('loose-private', 'Yerel/loose.md', 'Undo a release: revert the previous commit, then deploy again. ' + MARKER)
        self.config('on')
        self.auto()
        self.assertIn('deploy-private', self.sent_titles())
        self.assertIn(MARKER, self.payload())
        # The earlier answer stays cached: the narrower card set is a new request, never that answer.
        self.calls.clear()
        self.policy({'local_only_folders': ['Yerel']})
        result = self.auto()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.sent_titles() - {'open'}, {'deploy'})
        self.assertNotIn(MARKER, self.payload())
        # A local-only strict match is still delivered locally.
        self.assertIn('deploy-private', {r['id'] for r in result['records']})

    def test_auto_context_covers_a_note_created_after_the_policy(self):
        self.policy({'local_only_folders': ['Yerel']})
        self.note('deploy', 'Acik/deploy.md', AUTO_TEXT)
        self.note('deploy-new', 'Yerel/new/deploy.md', 'Quartz site deploy: the server pulls main after a push.')
        self.config('on')
        self.auto()
        self.assertEqual(self.sent_titles() - {'open'}, {'deploy'})

    def test_note_moved_into_a_listed_folder_before_sync_is_not_sent(self):
        self.note('moved', 'Acik/moved.md', AUTO_TEXT + ' MARKERMOVED')
        self.policy({'local_only_folders': ['Yerel']})
        self.config('on', features=('context', 'auto_context'))
        # The index still names the old, open path; the file now lives in the listed folder.
        (self.vault / 'Acik/moved.md').rename(self.vault / 'Yerel/moved.md')
        self.manual()
        self.auto()
        self.assertTrue(self.calls)
        self.assertNotIn('MARKERMOVED', self.payload())

    # --- jev-review, jev-answer, jev-memory -----------------------------------------------

    def explicit_paths(self, transport):
        hidden = next(r for r in self.store.candidates('short notes', project='quartz') if r['id'] == 'hidden')
        review = advisor.review_candidate(self.store, self.proposal(hidden), project='quartz', transport=transport)
        answer = advisor.verify_answer(self.store, [dict(text='Use short notes for Quartz.',
                                                         citations=self.evidence(hidden))],
                                       project='quartz', transport=transport)
        memory = assess_memory(self.store, self.proposal(hidden), project='quartz', transport=transport)
        return review, answer, memory

    def test_review_answer_and_memory_refuse_a_listed_source(self):
        self.config('on')
        # Positive control: without the policy each of the three requests carries the source.
        for index, result in enumerate(self.explicit_paths(self.refuse)):
            with self.subTest(path=('review', 'answer', 'memory')[index]):
                self.assertIn(MARKER, json.dumps(self.calls[index], ensure_ascii=False))
        self.calls.clear()
        self.policy({'local_only_files': ['Yerel/hidden.md']})
        review, answer, memory = self.explicit_paths(self.refuse)
        self.assertFalse(self.calls)
        self.assertEqual(review['jev']['diagnostics'], ['source_local_only'])
        self.assertEqual(answer['claims'][0]['diagnostics'], ['source_local_only'])
        self.assertEqual(memory['diagnostics'], ['source_local_only'])

    # --- fail closed ----------------------------------------------------------------------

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
    )

    def test_unusable_policy_makes_no_remote_request_on_any_path(self):
        self.note('deploy', 'Acik/deploy.md', AUTO_TEXT)
        self.config('on')
        local = self.store.retrieve('short notes', project='quartz')
        for raw in self.INVALID:
            with self.subTest(policy=raw):
                self.policy(raw)
                manual = self.manual(transport=self.refuse)
                self.assertEqual(manual['records'], local['records'])
                self.assertTrue(manual['jev']['degraded'])
                self.assertEqual(manual['jev']['diagnostics'], ['remote_policy_invalid'])
                strict = self.store.context_for('claude', AUTO_QUERY, project='quartz', strict=True)
                self.assertEqual(self.auto(transport=self.refuse), strict)
                open_note = next(r for r in self.store.candidates('short notes', project='quartz')
                                 if r['id'] == 'open')
                review = advisor.review_candidate(self.store, self.proposal(open_note), project='quartz',
                                                  transport=self.refuse)
                self.assertEqual(review['jev']['diagnostics'], ['remote_policy_invalid'])
                answer = advisor.verify_answer(self.store, [dict(text='Use short notes for Quartz.',
                                                                 citations=self.evidence(open_note))],
                                               project='quartz', transport=self.refuse)
                self.assertEqual(answer['claims'][0]['diagnostics'], ['remote_policy_invalid'])
                memory = assess_memory(self.store, self.proposal(open_note), project='quartz', transport=self.refuse)
                self.assertEqual(memory['diagnostics'], ['remote_policy_invalid'])
                self.assertFalse(self.calls)
                self.assertEqual(advisor.remote_policy_status(self.vault)['status'], 'error')
        self.assertIn('skipped_remote_policy', (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8'))

    def test_deep_json_and_unusable_path_text_fail_closed(self):
        self.config()
        invalid = (
            '{"local_only_folders":' + '[' * 1500 + '0' + ']' * 1500 + '}',
            r'{"local_only_folders": ["Yerel\u0000"]}',
            r'{"local_only_files": ["Yerel/hidden\ud800.md"]}',
        )
        for raw in invalid:
            with self.subTest(case=raw[:60]):
                self.policy(raw)
                result = self.manual(transport=self.refuse)
                self.assertEqual(result['jev']['diagnostics'], ['remote_policy_invalid'])
                self.assertEqual(advisor.remote_policy_status(self.vault)['status'], 'error')
                self.assertFalse(self.calls)

    def test_redirected_or_unreadable_policy_fails_closed(self):
        self.config()
        path = self.vault / POLICY
        path.mkdir()
        self.assertEqual(self.manual(transport=self.refuse)['jev']['diagnostics'], ['remote_policy_invalid'])
        path.rmdir()
        target = self.vault / 'policy-target.json'
        target.write_text('{"local_only_folders": []}', encoding='utf-8')
        try:
            path.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assertEqual(self.manual(transport=self.refuse)['jev']['diagnostics'], ['remote_policy_invalid'])
        self.assertFalse(self.calls)

    def test_directory_link_into_a_listed_folder_is_not_sent(self):
        try:
            (self.vault / 'Takma').symlink_to(self.vault / 'Yerel', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.note('linked', 'Takma/linked.md', TEXT + ' ' + MARKER + ' linked.')
        self.policy({'local_only_folders': ['Yerel']})
        self.config()
        self.manual()
        self.assertEqual(self.sent_ids(), {'open'})
        self.assertNotIn(MARKER, self.payload())
        self.policy({'local_only_files': ['Yerel/linked.md']})
        self.calls.clear()
        self.manual()
        self.assertNotIn('linked', self.sent_ids())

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
        with patch.object(advisor.os, 'fstat', later_fstat):
            status = advisor.remote_policy_status(self.vault)
        self.assertEqual((status['status'], status.get('error')), ('error', 'remote policy file changed while it was read'))
        with patch.object(advisor.os.path, 'samestat', return_value=False):
            status = advisor.remote_policy_status(self.vault)
        self.assertEqual((status['status'], status.get('error')), ('error', 'remote policy file changed while it was read'))
        self.assertEqual(advisor.remote_policy_status(self.vault)['status'], 'ok')

    def test_unreadable_policy_is_invalid_not_absent(self):
        self.policy({'local_only_folders': []})
        self.config()
        real_open = os.open

        def refused(path, *args, **kwargs):
            if str(path).endswith(POLICY):
                raise PermissionError(13, 'synthetic', str(path))
            return real_open(path, *args, **kwargs)
        with patch.object(advisor.os, 'open', refused):
            result = self.manual(transport=self.refuse)
            status = advisor.remote_policy_status(self.vault)
        self.assertEqual(result['jev']['diagnostics'], ['remote_policy_invalid'])
        self.assertEqual(status['status'], 'error')
        self.assertFalse(self.calls)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX FIFO')
    def test_fifo_policy_is_rejected_without_blocking(self):
        os.mkfifo(self.vault / POLICY)
        self.config()
        self.assertEqual(self.manual(transport=self.refuse)['jev']['diagnostics'], ['remote_policy_invalid'])
        self.assertFalse(self.calls)

    def test_jev_off_never_reads_the_policy(self):
        self.policy('{not json')
        local = self.store.retrieve('short notes', project='quartz')
        with patch.object(advisor, 'read_remote_policy', side_effect=AssertionError('read')) as reader:
            result = self.manual(transport=self.refuse)
            self.auto(transport=self.refuse)
            self.explicit_paths(self.refuse)
        reader.assert_not_called()
        self.assertFalse(self.calls)
        self.assertEqual(result['records'], local['records'])
        self.assertEqual(result['jev']['mode'], 'off')

    # --- status ---------------------------------------------------------------------------

    def test_status_reports_absent_valid_and_broken(self):
        self.assertEqual(advisor.remote_policy_status(self.vault), {'status': 'absent'})
        self.policy({'local_only_folders': ['Yerel', 'Yok'], 'local_only_files': ['tek.md']})
        self.assertEqual(advisor.remote_policy_status(self.vault),
                         {'status': 'ok', 'local_only_folders': ['Yerel', 'Yok'], 'local_only_files': ['tek.md'],
                          'missing_folders': ['Yok'], 'missing_files': ['tek.md'], 'files_naming_folders': []})
        self.policy('{')
        status = advisor.remote_policy_status(self.vault)
        self.assertEqual((status['status'], status['remote_requests']), ('error', 'blocked'))


class RemotePolicyCliTest(unittest.TestCase):
    def test_jev_status_and_doctor_show_the_policy(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            vault, state = root / 'vault', root / 'state'
            (vault / 'Yerel').mkdir(parents=True)
            env = isolated_env(root / 'home')

            def cli(*arguments):
                output = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', vault, '--state', state, *arguments], ROOT, env)
                self.assertEqual(output.returncode, 0, output.stderr)
                return json.loads(output.stdout)

            # Without the file the JSON is the same as before the policy existed.
            self.assertNotIn('remote_policy', cli('jev', 'status'))
            (vault / '.beyin-remote.json').write_text('{"local_only_folders": ["Yerel"]}', encoding='utf-8')
            self.assertEqual(cli('jev', 'status')['remote_policy']['local_only_folders'], ['Yerel'])
            cli('jev', 'shadow')
            (vault / '.beyin-remote.json').write_text('{"local_only_folders": "Yerel"}', encoding='utf-8')
            status = cli('jev', 'status')
            self.assertEqual(status['remote_policy']['status'], 'error')
            self.assertEqual(cli('doctor')['jev']['remote_policy']['status'], 'error')
            (vault / '.beyin-remote.json').unlink()
            self.assertNotIn('remote_policy', cli('doctor')['jev'])
            self.assertNotIn('remote_policy', cli('jev', 'status'))
            spec = importlib.util.spec_from_file_location('v3_remote_policy_entry', ROOT / 'scripts/beyin_entry.py')
            entry = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(entry)
            self.assertIn('(.beyin-remote.json) geçersiz', entry.human_result(status, 'jev'))

    def test_human_status_counts_missing_folders(self):
        spec = importlib.util.spec_from_file_location('v3_remote_policy_entry', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        policy = dict(status='ok', local_only_folders=['Yerell'], local_only_files=[], missing_folders=['Yerell'])
        self.assertIn('Yalnız yerelde kalan (.beyin-remote.json): 1 klasör, 0 dosya; bulunamayan: 1.',
                      entry.jev_lines(dict(remote_policy=policy)))
        # Nothing missing: the line is the same as before.
        policy['missing_folders'] = []
        self.assertIn('Yalnız yerelde kalan (.beyin-remote.json): 1 klasör, 0 dosya.',
                      entry.jev_lines(dict(remote_policy=policy)))


if __name__ == '__main__':
    unittest.main()
