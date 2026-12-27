"""Jev pre-send gate: the secret scan reads plain source text, and the per-turn path keeps its budget.

Synthetic and offline: every provider is an in-process transport; no key, network or real vault.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import unhurried_advisor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
from beyin_v3_memory_assessment import assess_memory
from beyin_v3_secrets import redact

MARKER = 'hunter2Hunter2X9q'  # a harmless value the product's own scanner recognizes
QUERY = 'how do we deploy the quartz site'


def _answer(body):
    """A well-formed answer for any question type, so the request itself is what is tested."""
    answers = {}
    for name, question in body.get('questions', {}).items():
        kind = question.get('type')
        if kind == 'score':
            answers[name] = dict(type='score', score=2.0)
        elif kind == 'noul':
            answers[name] = dict(type='noul', noul=0.9)
        else:
            options = list(question.get('criteria') or ('supports', 'contradicts', 'says_nothing'))
            probabilities = {option: 0.0 for option in options}
            probabilities[options[0]] = 1.0
            answers[name] = dict(type='choice', choice=options[0], confidence=0.99,
                                 probabilities=probabilities)
    return {'answers': answers}


def _key_body():
    """Deterministic base64 lines shaped like a PEM private key body (not a real key)."""
    seed, lines = b'synthetic', []
    for _ in range(25):
        seed = hashlib.sha256(seed).digest()
        lines.append(base64.b64encode(seed + hashlib.sha256(seed).digest()[:16]).decode()[:64])
    return lines


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(root / 'state', self.vault)
        self.state = self.store.state_dir
        self.calls = []
        env = patch.dict(os.environ, {'TYPESAFE_API_KEY': 'synthetic-key'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        unhurried_advisor(self, advisor)

    def note(self, ident, text, **extra):
        path = self.vault / (ident + '.md')
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, title=ident, text=text, source=path.name, **extra))

    def transport(self, url, body, key, timeout):
        self.calls.append((body, timeout))
        return _answer(body)

    def sent(self):
        return json.dumps([body for body, _timeout in self.calls], ensure_ascii=False)


class ExplicitPathsScanPlainTextTest(_Base):
    """context --jev, jev-answer, jev-review and jev-memory serialize note text before the scan."""

    def setUp(self):
        super().setUp()
        # The client's own tests cover its deadline; here a loaded runner must not time out.
        clock = patch.object(client, 'time', wraps=time)
        clock.start().monotonic.return_value = 1.0
        self.addCleanup(clock.stop)
        (self.state / 'jev.json').write_text(json.dumps({'mode': 'on', 'timeout': 10}), encoding='utf-8')
        self.quote = 'Quartz deploy rollback runs make rollback.'
        self.text = '# Sunucu notlari\n\n' + self.quote + '\npassword: ' + MARKER + '\nQuartz deploy checks the tag first.\n'
        self.row = self.note('server', self.text, project='quartz')
        self.other = self.note('plain', 'Quartz deploy steps: push to main, the site server pulls.', project='quartz')
        # The scanner itself recognizes this note; only the form of its input hid it.
        self.assertEqual(redact(self.text, self.state)[1], 1)

    def evidence(self):
        return [dict(record_id='server', source_sha256=self.row['source_sha256'], quote=self.quote)]

    def proposal(self):
        return dict(status='proposed', project='quartz', claim='Quartz rollback uses make rollback.',
                    evidence=self.evidence())

    def test_context_jev_never_sends_a_line_leading_secret(self):
        result = advisor.advise_context(self.store, 'quartz deploy rollback', project='quartz',
                                        transport=self.transport)
        self.assertNotIn(MARKER, self.sent())
        sent_ids = [c['id'] for body, _t in self.calls for c in body['state']['candidates']]
        self.assertNotIn('server', sent_ids)
        # The note stays a local result; only the remote judgement leaves it out.
        self.assertIn('server', [r['id'] for r in result['records']])

    def test_jev_answer_never_sends_a_line_leading_secret(self):
        claims = [dict(text='Quartz rollback uses make rollback.', citations=self.evidence())]
        result = advisor.verify_answer(self.store, claims, project='quartz', transport=self.transport)
        self.assertNotIn(MARKER, self.sent())
        self.assertEqual([(r['verdict'], r['diagnostics']) for r in result['claims']],
                         [('degraded', ['context_sensitive'])])

    def test_jev_review_never_sends_a_line_leading_secret(self):
        result = advisor.review_candidate(self.store, self.proposal(), project='quartz', transport=self.transport)
        self.assertNotIn(MARKER, self.sent())
        self.assertIn('source_context_unavailable', result['jev']['diagnostics'])

    def test_jev_memory_never_sends_a_line_leading_secret(self):
        result = assess_memory(self.store, self.proposal(), project='quartz', transport=self.transport)
        self.assertNotIn(MARKER, self.sent())
        self.assertIn('advisor_sensitive_or_invalid_input', result['diagnostics'])

    def test_other_line_leading_forms_are_caught_as_well(self):
        forms = ('parola = ' + MARKER, 'password=\'' + MARKER + '\'', '\tpassword\t=\t' + MARKER,
                 'curl -u admin:' + MARKER + ' https://example.invalid')
        for i, form in enumerate(forms):
            with self.subTest(form=form):
                text = '# Sunucu\n\nQuartz deploy rollback notes.\n' + form + '\n'
                self.note('form%d' % i, text, project='quartz')
                self.calls.clear()
                advisor.advise_context(self.store, 'quartz deploy rollback', project='quartz',
                                       transport=self.transport)
                self.assertNotIn(MARKER, self.sent())

    def test_a_clean_note_is_still_judged(self):
        self.note('clean', '# Sunucu notlari\n\n' + self.quote + '\nQuartz deploy checks the tag first.\n',
                  project='quartz')
        advisor.advise_context(self.store, 'quartz deploy rollback', project='quartz', transport=self.transport)
        sent_ids = {c['id'] for body, _t in self.calls for c in body['state']['candidates']}
        self.assertEqual(sent_ids, {'clean', 'plain'})


class SendabilityUsesTheWholeRecordTest(_Base):
    """A window cut from a note can hide the part of a secret the scanner needs (a PEM header)."""

    def setUp(self):
        super().setUp()
        clock = patch.object(client, 'time', wraps=time)
        clock.start().monotonic.return_value = 1.0
        self.addCleanup(clock.stop)
        self.body = _key_body()
        self.text = ('# Sunucu erisimi\n\n-----BEGIN RSA PRIVATE KEY-----\n' + '\n'.join(self.body)
                     + '\n-----END RSA PRIVATE KEY-----\nDeploy geri alma komutu: quartz rollback calistir, '
                     'quartz deploy etiketini kontrol et, quartz site geri alma tamam.\n')
        self.note('access', self.text, project='quartz')
        self.assertGreaterEqual(redact(self.text, self.state)[1], 1)

    def leaked_lines(self):
        sent = self.sent()
        return [line for line in self.body if line in sent or line[:40] in sent]

    def test_context_jev_sends_no_key_body_without_its_header(self):
        (self.state / 'jev.json').write_text(json.dumps({'mode': 'on', 'timeout': 10}), encoding='utf-8')
        advisor.advise_context(self.store, 'quartz deploy geri alma', project='quartz', transport=self.transport)
        self.assertEqual(self.leaked_lines(), [])
        self.assertNotIn('Sunucu erisimi', self.sent())

    def test_auto_context_does_not_send_a_record_that_holds_a_secret(self):
        client.set_mode(self.state, 'on', enable=['auto_context'])
        self.note('plain', 'Quartz deploy steps: push to main, the site server pulls.')
        local = self.store.context_for('claude', 'quartz deploy geri alma site', strict=True)
        self.assertIn('access', [r['id'] for r in local['records']])
        result = advisor.auto_context(self.store, 'claude', 'quartz deploy geri alma site', local,
                                      budget_chars=6000, transport=self.transport)
        self.assertEqual(self.leaked_lines(), [])
        self.assertNotIn('Sunucu erisimi', self.sent())
        self.assertNotIn('access', [n['title'] for body, _t in self.calls for n in body['state']['notes'].values()])
        # The strict match is the user's own local result and stays delivered.
        self.assertIn('access', [r['id'] for r in result['records']])

    def test_auto_context_keeps_the_skip_record_when_nothing_is_sendable(self):
        client.set_mode(self.state, 'on', enable=['auto_context'])
        local = self.store.context_for('claude', 'quartz deploy geri alma site', strict=True)
        result = advisor.auto_context(self.store, 'claude', 'quartz deploy geri alma site', local,
                                      budget_chars=6000, transport=self.transport)
        self.assertEqual(result, local)
        self.assertFalse(self.calls)
        rows = [json.loads(line) for line in (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual([row['outcome'] for row in rows], ['skipped_sensitive'])


class AutoContextBudgetTest(_Base):
    """The per-turn hook hands auto_context what is left of its budget; local work counts against it."""

    def setUp(self):
        super().setUp()
        self.note('deploy', 'Quartz deploy steps: push to main, the site server pulls.')
        self.note('pricing', 'Quartz pricing: deploy the yearly plan at ninety dollars.')
        self.note('rollback', 'Undo a release: revert the previous commit, then deploy again.')
        client.set_mode(self.state, 'on', enable=['auto_context'])

    def slow_candidates(self, seconds):
        real = self.store.candidates

        def candidates(*args, **kwargs):
            time.sleep(seconds)
            return real(*args, **kwargs)
        return patch.object(self.store, 'candidates', side_effect=candidates)

    def test_no_call_once_local_work_has_used_the_budget(self):
        local = self.store.context_for('claude', QUERY, strict=True)
        with self.slow_candidates(3.0):
            started = time.monotonic()
            result = advisor.auto_context(self.store, 'claude', QUERY, local, budget_chars=6000,
                                          timeout_cap=0.8, transport=self.transport)
            elapsed = time.monotonic() - started
        self.assertFalse(self.calls, 'the provider was asked after the hook budget was spent')
        self.assertEqual(result, local)
        # A slow local scan is abandoned at the budget, not waited for (generous for loaded runners).
        self.assertLess(elapsed, 2.5)

    def test_provider_wait_is_what_local_work_left_of_the_cap(self):
        local = self.store.context_for('claude', QUERY, strict=True)
        with self.slow_candidates(0.5):
            advisor.auto_context(self.store, 'claude', QUERY, local, budget_chars=6000,
                                 timeout_cap=3.0, transport=self.transport)
        self.assertEqual(len(self.calls), 1)
        self.assertLessEqual(self.calls[0][1], 2.5)

    def test_no_full_index_eligibility_pass_on_the_hook_path(self):
        local = self.store.context_for('claude', QUERY, strict=True)
        real = self.store._eligible
        passes = []

        def spy(*args, records=None, **kwargs):
            if records is None:
                passes.append(args)
            return real(*args, records=records, **kwargs)
        with patch.object(self.store, '_eligible', side_effect=spy):
            advisor.auto_context(self.store, 'claude', QUERY, local, budget_chars=6000, transport=self.transport)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(passes, [])

    def test_lookup_by_ids_matches_the_full_pass(self):
        self.note('private', 'Quartz deploy private.', visibility='private')
        self.note('old', 'Quartz deploy old steps.')
        self.note('new', 'Quartz deploy new steps.', supersedes=['old'])
        self.note('done', 'Quartz deploy closed.', status='archived')
        self.note('other', 'Other project deploy.', project='elsewhere')
        self.note('stale', 'Quartz deploy stale.')
        (self.vault / 'stale.md').write_text('changed on disk', encoding='utf-8')
        ids = {'deploy', 'pricing', 'private', 'old', 'new', 'done', 'other', 'stale', 'missing'}
        for project in (None, 'elsewhere'):
            with self.subTest(project=project):
                full = advisor._eligible(self.store, project)
                narrow = advisor._eligible(self.store, project, ids=ids)
                self.assertEqual(narrow, {k: v for k, v in full.items() if k in ids})



class ChangedBetweenCheckAndDispatchTest(_Base):
    """What was checked under one setting is never sent under another one."""

    def setUp(self):
        super().setUp()
        clock = patch.object(client, 'time', wraps=time)
        clock.start().monotonic.return_value = 1.0
        self.addCleanup(clock.stop)
        os.environ['GEMINI_API_KEY'] = 'synthetic-gemini'
        self.quote = 'Quartz deploy rollback runs make rollback.'
        self.row = self.note('server', '# Sunucu\n\n' + self.quote + '\n', project='quartz')

    def evidence(self):
        return [dict(record_id=self.row['id'], source_sha256=self.row['source_sha256'], quote=self.quote)]

    def proposal(self):
        return dict(status='proposed', project='quartz', claim='Quartz rollback uses make rollback.', evidence=self.evidence())

    def paths(self):
        def auto():
            local = self.store.context_for('claude', 'quartz deploy rollback', strict=True)
            return advisor.auto_context(self.store, 'claude', 'quartz deploy rollback', local, budget_chars=6000,
                                        transport=self.transport)
        claims = [dict(text='Quartz rollback uses make rollback.', citations=self.evidence())]
        return dict(
            context=lambda: advisor.advise_context(self.store, 'quartz deploy rollback', project='quartz', transport=self.transport),
            review=lambda: advisor.review_candidate(self.store, self.proposal(), project='quartz', transport=self.transport),
            answer=lambda: advisor.verify_answer(self.store, claims, project='quartz', transport=self.transport),
            memory=lambda: assess_memory(self.store, self.proposal(), project='quartz', transport=self.transport),
            auto_context=auto)

    def run_with(self, change, path):
        """Run one advisor path; `change` happens after its checks, as the client is called."""
        self.calls.clear()
        real, reached, once = client.evaluate, [], threading.Lock()

        def evaluate(*args, **kwargs):
            with once:  # a split pool calls from several threads: one change, seen by all of them
                if not reached:
                    change()
                reached.append(True)
            return real(*args, **kwargs)
        with patch.object(client, 'evaluate', evaluate):
            self.paths()[path]()
        return bool(reached)

    def test_every_path_sends_when_nothing_changes(self):
        for path in self.paths():
            with self.subTest(path=path):
                client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
                self.assertTrue(self.run_with(lambda: None, path))
                self.assertEqual(len(self.calls), 1)

    def test_switching_on_during_a_review_never_sends_unscreened_evidence(self):
        self.row = self.note('local', '# Sunucu\n\n' + self.quote + '\npassword: ' + MARKER + '\n', project='quartz',
                             remote_allowed=False)
        for before in (dict(mode='off'), dict(mode='on', disable=['review'])):
            for provider in ('typesafe', 'google'):
                with self.subTest(before=before, provider=provider):
                    client.set_mode(self.state, **before)
                    self.assertTrue(self.run_with(
                        lambda: client.set_mode(self.state, 'shadow', provider=provider, enable=['review']), 'review'))
                    self.assertFalse(self.calls)

    def test_a_provider_chosen_during_the_checks_gets_nothing_from_that_call(self):
        for path in self.paths():
            with self.subTest(path=path):
                client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
                self.assertTrue(self.run_with(lambda: client.set_mode(self.state, 'on', provider='google'), path))
                self.assertFalse(self.calls)

    def test_a_change_during_the_last_source_check_still_stops_the_request(self):
        changes = dict(off=lambda: client.set_mode(self.state, 'off'),
                       provider=lambda: client.set_mode(self.state, 'on', provider='google'),
                       kill_switch=lambda: (self.state / 'jev.disabled').write_text(''))
        real = advisor._source_guard
        for path in self.paths():
            for name, change in changes.items():
                with self.subTest(path=path, change=name):
                    (self.state / 'jev.disabled').unlink(missing_ok=True)
                    client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
                    self.calls.clear()
                    checks, results = [], []

                    def guard(*args, **kwargs):
                        check = real(*args, **kwargs)

                        def run():
                            ready = check()
                            checks.append(ready)
                            if len(checks) == 2:  # the check in the dispatch worker
                                change()
                            return ready
                        return run
                    evaluate = client.evaluate
                    with patch.object(advisor, '_source_guard', guard), \
                            patch('beyin_v3_memory_assessment._source_guard', guard), \
                            patch.object(client, 'evaluate', lambda *a, **k: results.append(evaluate(*a, **k)) or results[-1]):
                        self.paths()[path]()
                    self.assertEqual(checks, [True, True])
                    self.assertFalse(self.calls)
                    self.assertEqual([(r['diagnostics'], r['network_requests'], r['http_requests']) for r in results],
                                     [(['configuration_changed'], 0, 0)])
        (self.state / 'jev.disabled').unlink(missing_ok=True)

    def test_a_key_file_changed_during_the_last_source_check_stops_the_request(self):
        keyfile = self.state / 'keys.env'
        real = advisor._source_guard
        for name, change in (('address', lambda: keyfile.write_text('TYPESAFE_BASE_URL=https://b.invalid')),
                             ('key', lambda: keyfile.write_text('TYPESAFE_BASE_URL=https://a.invalid\nTYPESAFE_API_KEY=other')),
                             ('removed', keyfile.unlink), ('nothing', lambda: None)):
            with self.subTest(change=name), patch.dict(os.environ):
                del os.environ['TYPESAFE_API_KEY']
                keyfile.write_text('TYPESAFE_BASE_URL=https://a.invalid\nTYPESAFE_API_KEY=synthetic-key')
                (self.state / 'jev.json').write_text(json.dumps(dict(mode='on', env_file=str(keyfile))), encoding='utf-8')
                self.calls.clear()
                checks = []

                def guard(*args, **kwargs):
                    check = real(*args, **kwargs)

                    def run():
                        checks.append(check())
                        if len(checks) == 2: change()
                        return checks[-1]
                    return run
                with patch.object(advisor, '_source_guard', guard):
                    result = self.paths()['context']()['jev']
                self.assertEqual(len(self.calls), int(name == 'nothing'))
                if name != 'nothing':
                    self.assertEqual((result['network_requests'], result['http_requests']), (0, 0))

    def test_laya_reads_the_setting_after_the_source_check(self):
        import beyin_v3_laya as laya
        client.set_mode(self.state, 'shadow', provider='laya')
        sent, checks = [], []

        def guard():
            checks.append(True)
            if len(checks) == 3:  # before the call, in the worker, then before the first request
                client.set_mode(self.state, 'off')
            return True
        card = dict(id='one', title='A', statement='B', scope='user', domains=['all'])
        with patch.object(laya, 'post', lambda *args: sent.append(args) or {}):
            result = client.evaluate(self.state, 'question', [card], source_guard=guard)
        self.assertEqual((len(checks), sent, result['http_requests']), (3, [], 0))
        self.assertIn('configuration_changed', result['diagnostics'])

    def test_a_pool_split_into_several_requests_is_bound_too(self):
        for i in range(5):
            self.note('extra%d' % i, 'Quartz deploy rollback step %d. ' % i + 'Uzun metin. ' * 60, project='quartz')
        (self.state / 'jev.json').write_text(json.dumps(dict(mode='on', max_input_chars=6000)), encoding='utf-8')
        self.assertTrue(self.run_with(lambda: None, 'context'))
        self.assertGreater(len(self.calls), 1)
        self.assertTrue(self.run_with(lambda: client.set_mode(self.state, 'on', provider='google'), 'context'))
        self.assertFalse(self.calls)

    def test_a_folder_rule_written_during_the_checks_is_honoured(self):
        policy = self.vault / '.beyin-remote.json'
        for path in self.paths():
            for text in ('{"local_only_files": ["server.md"]}', '{broken'):
                with self.subTest(path=path, text=text):
                    # Saving the setting again also keeps an earlier answer out of the cache.
                    client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
                    try:
                        self.assertTrue(self.run_with(lambda: policy.write_text(text, encoding='utf-8'), path))
                    finally:
                        policy.unlink()
                    self.assertFalse(self.calls)

    def test_a_note_edited_during_the_checks_is_not_sent(self):
        client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
        source = self.vault / 'server.md'
        original = source.read_bytes()
        for path in self.paths():
            with self.subTest(path=path):
                try:
                    self.assertTrue(self.run_with(
                        lambda: source.write_bytes(b'---\nremote_allowed: false\n---\n' + original), path))
                finally:
                    source.write_bytes(original)
                self.assertFalse(self.calls)

    def test_a_permission_changed_only_in_the_index_is_honoured(self):
        # update_task leaves the Markdown file, and so its hash, as it was.
        for path in self.paths():
            for change in (dict(remote_allowed=False), dict(sensitivity='sensitive'), dict(visibility='private'),
                           dict(project='elsewhere')):  # still sendable, but no longer in the scope that was asked
                with self.subTest(path=path, change=change):
                    client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
                    row = next(r for r in self.store._records() if r['id'] == 'server')
                    before = {k: row.get(k) for k in change}
                    try:
                        self.assertTrue(self.run_with(lambda: self.store.update_task('server', row['revision'], change), path))
                    finally:
                        self.store.update_task('server', row['revision'] + 1, dict(dict(
                            remote_allowed=True, sensitivity='internal', visibility='internal'), **{
                                k: v for k, v in before.items() if v is not None}))
                    self.assertFalse(self.calls)

    def test_a_row_rewritten_under_the_same_revision_is_honoured(self):
        def rewrite(change=None):
            with self.store._connect() as db:
                [payload] = db.execute("SELECT payload FROM records WHERE id='server'").fetchone()
                db.execute("UPDATE records SET payload=? WHERE id='server'", (change or json.dumps(dict(json.loads(payload), remote_allowed=False)),))
            return payload
        for path in self.paths():
            with self.subTest(path=path):
                client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
                before = []
                try:
                    self.assertTrue(self.run_with(lambda: before.append(rewrite()), path))
                finally:
                    rewrite(*before)
                self.assertFalse(self.calls)

    def test_a_local_only_neighbour_does_not_stop_the_notes_that_may_be_sent(self):
        self.note('home', 'Quartz deploy rollback at home.', project='quartz')
        (self.vault / '.beyin-remote.json').write_text('{"local_only_files": ["home.md"]}', encoding='utf-8')
        client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
        for path in ('context', 'auto_context'):
            with self.subTest(path=path):
                self.assertTrue(self.run_with(lambda: None, path))
                self.assertEqual(len(self.calls), 1)
                self.assertNotIn('at home', self.sent())


class HomepageStaysOnTheBudgetPathTest(unittest.TestCase):
    """A workspace homepage among the involved records must not bring back a full-index pass."""

    QUERY = 'quartz deploy rollback dashboard date'

    def setUp(self):
        from beyin_v3_homepages import create
        from beyin_v3_sync import SyncEngine
        env = patch.dict(os.environ, {'TYPESAFE_API_KEY': 'synthetic-key'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        unhurried_advisor(self, advisor)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name) / 'vault'
        self.vault.mkdir()
        self.engine = SyncEngine(self.vault, Path(tmp.name) / 'state')
        self.addCleanup(self.engine.store.close)
        self.engine.note_create('notes/source.md', 'Quartz deploy rollback date.', {
            'id': 'appointment', 'project': 'quartz', 'facts': {'date': '2026-12-01'}})
        create(self.engine, {'source': 'notes/Home.md', 'expected_sha256': None,
                             'title': 'Quartz deploy rollback dashboard', 'project': 'quartz',
                             'selections': [{'source': 'notes/source.md', 'fields': [
                                 {'field': 'facts.date', 'label': 'Quartz rollback date', 'editable': False}]}]})
        self.store = self.engine.store
        self.page = next(r for r in self.store._records() if r['source'] == 'notes/Home.md')
        self.assertTrue(self.store._homepage_dependent([self.page]))
        client.set_mode(self.store.state_dir, 'on', enable=['auto_context'])
        self.calls = []

    def transport(self, url, body, key, timeout):
        self.calls.append(body)
        return _answer(body)

    def test_homepage_strict_hit_makes_no_full_index_pass(self):
        local = self.store.context_for('claude', self.QUERY, strict=True)
        self.assertIn(self.page['id'], [r['id'] for r in local['records']])
        real = self.store._eligible
        passes = []

        def spy(*args, records=None, **kwargs):
            if records is None:
                passes.append(args)
            return real(*args, records=records, **kwargs)
        with patch.object(self.store, '_eligible', side_effect=spy):
            advisor.auto_context(self.store, 'claude', self.QUERY, local, budget_chars=6000,
                                 transport=self.transport)
        self.assertEqual(passes, [])
        # The homepage was judged, so the guard and the re-checks after the answer ran on it.
        self.assertEqual(len(self.calls), 1)
        titles = [n['title'] for n in self.calls[0]['state']['notes'].values()]
        self.assertIn('Quartz deploy rollback dashboard', titles)

    def test_lookup_by_ids_matches_the_full_pass_for_a_homepage(self):
        ids = {self.page['id'], 'appointment'}
        source = self.vault / 'notes/source.md'
        cases = [('valid', lambda: None),
                 ('changed dependency', lambda: source.write_bytes(source.read_bytes() + b'\nchanged\n')),
                 ('missing dependency', source.unlink)]
        for name, change in cases:
            change()
            with self.subTest(name):
                for project in (None, 'quartz'):
                    full = advisor._eligible(self.store, project)
                    narrow = advisor._eligible(self.store, project, ids=ids)
                    self.assertEqual(narrow, {k: v for k, v in full.items() if k in ids})
                    if name == 'valid':
                        self.assertIn(self.page['id'], narrow)
                    else:
                        self.assertNotIn(self.page['id'], narrow)


class SecretScanKeepsTheBudgetTest(_Base):
    """The whole-note secret scan grows with note length, so it runs under the hook's deadline."""

    def setUp(self):
        super().setUp()
        filler = '\n'.join('Quartz deploy rollback transcript line %d about the site.' % i for i in range(300))
        self.texts = {}
        for i in range(10):
            ident = 'transcript%d' % i
            self.texts[ident] = '# Transcript %d\n\nquartz deploy rollback pipeline notes\n' % i + filler
            self.note(ident, self.texts[ident])
        client.set_mode(self.state, 'on', enable=['auto_context'])
        self.query = 'how does the quartz deploy rollback pipeline work here'

    def scans(self, delay=0.0):
        """Count the scanner's reads of each note, optionally as slow as a long note under load."""
        real = advisor.redact
        counts = {}

        def counting(text, state, **kwargs):
            for ident, body in self.texts.items():
                if text.startswith(body):
                    counts[ident] = counts.get(ident, 0) + 1
            if delay and text.startswith('# Transcript'):
                time.sleep(delay)
            return real(text, state, **kwargs)
        return patch.object(advisor, 'redact', side_effect=counting), counts

    def test_each_note_is_scanned_once(self):
        local = self.store.context_for('claude', self.query, strict=True)
        spy, counts = self.scans()
        with spy:
            advisor.auto_context(self.store, 'claude', self.query, local, budget_chars=6000,
                                 timeout_cap=30.0, transport=self.transport)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(counts)
        self.assertEqual({ident: n for ident, n in counts.items() if n != 1}, {})

    def test_slow_secret_scans_end_at_the_budget_and_nothing_unscanned_is_sent(self):
        local = self.store.context_for('claude', self.query, strict=True)
        spy, counts = self.scans(delay=0.5)
        with spy:
            started = time.monotonic()
            result = advisor.auto_context(self.store, 'claude', self.query, local, budget_chars=6000,
                                          timeout_cap=1.0, transport=self.transport)
            elapsed = time.monotonic() - started
        self.assertFalse(self.calls, 'the provider was asked after the hook budget was spent')
        self.assertEqual(result, local)
        # Ten scans of 0.5 s each are not waited for (generous for loaded runners).
        self.assertLess(elapsed, 2.5)
        # The abandoned selection stops at its next step instead of scanning the whole pool.
        time.sleep(1.0)
        self.assertLessEqual(sum(counts.values()), 4)

if __name__ == '__main__':
    unittest.main()
