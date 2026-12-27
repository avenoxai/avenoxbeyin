"""The optional advisor over a synthetic vault: what is sent, what never is, and how an answer is applied.

Offline: every provider is an in-process transport; no key, network or real vault.
"""
import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
import tempfile
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, install, isolated_env, run_python, unhurried_advisor

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
import beyin_v3_passage as passage
from beyin_v3_memory_assessment import assess_memory
from beyin_v3_secrets import redact

MARKER = 'hunter2Hunter2X9q'  # a harmless value the product's own scanner recognizes
QUERY = 'how do we deploy the quartz site'


def steady_clock(test):
    """No deadline passes while local work is slow; the client's own tests cover its deadline."""
    clock = patch.object(client, 'time', wraps=time)
    clock.start().monotonic.return_value = 1.0
    test.addCleanup(clock.stop)


def start_env(test):
    env = patch.dict(os.environ, {'TYPESAFE_API_KEY': 'synthetic-key'}, clear=True)
    env.start()
    test.addCleanup(env.stop)


def jev_answers(body):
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


class AdvisorVault(unittest.TestCase):
    """An empty vault with an index, a synthetic key and a transport that keeps every request."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(root / 'state', self.vault)
        self.state = self.store.state_dir
        self.calls = []
        start_env(self)
        unhurried_advisor(self, advisor)

    def note(self, ident, text, **extra):
        path = self.vault / (ident + '.md')
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, title=ident, text=text, source=path.name, **extra))

    def transport(self, url, body, key, timeout):
        self.calls.append(body)
        return jev_answers(body)

    def sent(self):
        return json.dumps(self.calls, ensure_ascii=False)

    def sent_ids(self):
        return {card['id'] for body in self.calls for card in body['state'].get('candidates', [])}

    def sent_titles(self):
        return {note['title'] for body in self.calls for note in body['state'].get('notes', {}).values()}

    def config(self, **values):
        (self.state / 'jev.json').write_text(json.dumps(values), encoding='utf-8')

    def strict(self, query):
        return self.store.context_for('claude', query, strict=True)

    def auto(self, query, local=None, transport=None, **options):
        return advisor.auto_context(self.store, 'claude', query, local or self.strict(query),
                                    transport=transport or self.transport, **dict(dict(budget_chars=6000), **options))


class AdvisorTest(AdvisorVault):
    def setUp(self):
        AdvisorVault.setUp(self)  # by name: v3_jev_answer_test borrows this method
        steady_clock(self)
        self.a = self.record('a')
        self.b = self.record('b')

    def record(self, ident, **extra):
        text = 'Quartz project prefers short notes.'
        path = self.vault / (ident + '.md')
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, text=text, source=path.name,
                                      project=extra.pop('project', 'quartz'), **extra))

    def config(self, mode='shadow'):
        # The longest allowed timeout: the hand-off to the transport thread still waits in real time.
        (self.store.state_dir / 'jev.json').write_text(json.dumps({'mode': mode, 'timeout': 10}), encoding='utf-8')

    def transport(self, url, body, key, timeout):
        self.calls.append(body)
        cards = body['state']['candidates']
        return {'answers': {q: {'type': 'score', 'score': 2 if cards[int(q.split('_c')[1])]['id'] == 'a' else 1}
                            for q in body['questions']}}

    def context(self, query='short notes', transport=None, **kw):
        return advisor.advise_context(self.store, query, project='quartz', transport=transport or self.transport, **kw)

    def changing(self, change):
        """The transport, with something changed while the request is on its way."""
        def transport(*args):
            change()
            return self.transport(*args)
        return transport

    def edit_a(self):
        (self.vault / 'a.md').write_text('changed', encoding='utf-8')

    def proposal(self):
        return dict(status='proposed', project='quartz', claim='Use short notes for Quartz.',
                    evidence=[dict(record_id='a', source_sha256=self.a['source_sha256'],
                                   quote='Quartz project prefers short notes.')])

    def review(self, proposal=None, project='quartz', transport=None):
        return advisor.review_candidate(self.store, proposal or self.proposal(), project=project,
                                        transport=transport or self.transport)

    def test_nullable_titles_are_empty_bounded_and_do_not_mutate_records(self):
        self.config()
        for i, title in enumerate((None, '', 'Başlık ' * 40, 123)):
            with self.subTest(title=title):
                ident = 'nullable-' + str(i)
                self.record(ident, title=title)
                self.calls.clear()
                result = self.context()
                cards = {card['id']: card for card in self.calls[-1]['state']['candidates']}
                self.assertEqual(cards[ident]['title'], str(title or '')[:160])
                self.assertEqual(cards['b']['title'], '')
                self.assertFalse(result['jev']['degraded'])
                indexed = {r['id']: r for r in self.store.candidates('short notes', project='quartz')}
                self.assertEqual(indexed[ident]['title'], title)

    def test_off_has_no_calls_or_cache(self):
        local = self.store.retrieve('short notes', project='quartz')
        self.assertEqual(self.context()['records'], local['records'])
        self.assertFalse(self.calls)
        self.assertFalse((self.state / '.cache').exists())

    def test_shadow_retains_order_on_reranks_same_set(self):
        self.config()
        shadow = self.context()
        self.assertEqual([r['id'] for r in shadow['records']], ['b', 'a'])
        self.config('on')
        selected = self.context()
        self.assertEqual([r['id'] for r in selected['records']], ['a', 'b'])
        self.assertEqual([r['id'] for r in selected['citations']], ['a', 'b'])
        self.assertEqual(selected['used_chars'], shadow['used_chars'])

    def test_on_delivers_the_answering_passage_of_a_long_note_like_plain_context(self):
        # Longer than the delivery budget, with the answer at the end.
        text = '# Board meeting\n\n' + ''.join(
            f'## Agenda {i}\n\n' + 'Office plants were watered. ' * 30 + '\n\n' for i in range(14))
        text += '## Storage rent\n\nIt is 42.500 TL a month from January.\n'
        self.note('minutes', text, project='quartz')
        plain = self.store.retrieve('storage rent', project='quartz')
        self.assertIn('42.500 TL', plain['records'][0]['text'])
        self.config('on')
        result = self.context('storage rent')
        self.assertEqual((result['jev']['mode'], result['jev']['degraded']), ('on', False))
        self.assertEqual(result['records'], plain['records'])

    def test_scope_visibility_trust_and_stale_excluded_before_send(self):
        self.record('foreign', project='elsewhere')
        self.record('private', title=None, visibility='private')
        self.record('untrusted', trust='untrusted')
        self.record('stale')
        (self.vault / 'stale.md').write_text('changed', encoding='utf-8')
        self.config()
        self.context()
        self.assertEqual(self.sent_ids(), {'a', 'b'})

    def test_query_secret_stops_call_and_leaves_local_context(self):
        self.config()
        result = self.context('short notes password=123456789012')
        self.assertTrue(result['jev']['degraded'])
        self.assertFalse(self.calls)

    def test_private_or_missing_project_rejected(self):
        with self.assertRaises(ValueError):
            self.context(audience='private')
        with self.assertRaises(ValueError):
            advisor.advise_context(self.store, 'notes', project=None)

    def test_an_answer_is_dropped_when_its_basis_changed_or_the_provider_failed(self):
        def fail(*args):
            raise TimeoutError('must not appear')
        source = (self.vault / 'a.md').read_bytes()
        for name, transport, delivered in (
                ('source', self.changing(self.edit_a), ['b']),
                ('mode', self.changing(lambda: self.config('off')), ['b', 'a']),
                ('failure', fail, ['b', 'a'])):
            with self.subTest(name):
                (self.vault / 'a.md').write_bytes(source)
                self.config('on')
                result = self.context(transport=transport)
                self.assertEqual([r['id'] for r in result['records']], delivered)
                self.assertEqual(result['jev']['scores'], {})
                self.assertNotIn('must not appear', json.dumps(result))
                if name != 'mode':
                    self.assertTrue(result['jev']['degraded'])

    def test_review_never_mutates_database_or_source(self):
        self.config()
        before = self.store.database.read_bytes()
        result = self.review()
        self.assertFalse(result['memory_written'])
        self.assertFalse(result['approved'])
        self.assertFalse(result['jev']['degraded'])
        self.assertEqual(before, self.store.database.read_bytes())
        self.assertEqual(hashlib.sha256((self.vault / 'a.md').read_bytes()).hexdigest(), self.a['source_sha256'])

    def test_review_scope_quote_and_hash_are_exact(self):
        self.config()
        for field, value in [('record_id', 'absent'), ('source_sha256', 'wrong'), ('quote', 'invented')]:
            proposal = self.proposal()
            proposal['evidence'][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.review(proposal)
        with self.assertRaises(ValueError):
            self.review(project='elsewhere')
        self.assertFalse(self.calls)

    def test_review_rejects_source_drift_during_io(self):
        self.config()
        result = self.review(transport=self.changing(self.edit_a))
        self.assertTrue(result['jev']['degraded'])
        self.assertEqual(result['jev']['scores'], {})

    def advise_long_pool(self, fail_on=None):
        """Sixteen notes over the 800-character excerpt: too much for one 24,000-character request."""
        for i in range(advisor.MANUAL_POOL):
            text = f'Release planning note {i:02d}. ' + f'Checklist item {i} covers staging and rollback steps. ' * 30
            self.note(f'n{i:02d}', text, project='quartz')

        def transport(url, body, key, timeout):
            ids = [c['id'] for c in body['state']['candidates']]
            self.calls.append(dict(ids=ids, chars=len(json.dumps(body, ensure_ascii=False))))
            if fail_on in ids:
                raise TimeoutError('synthetic')
            return {'answers': {q: {'type': 'score', 'score': 2 if ids[int(q.split('_c')[1])] == 'n15' else 1}
                                for q in body['questions']}}
        local = self.store.retrieve('release planning', project='quartz')
        return local, self.context('release planning', transport)

    def test_large_pool_is_split_into_packages_that_fit(self):
        self.config('on')
        _local, result = self.advise_long_pool()
        jev = result['jev']
        self.assertFalse(jev['degraded'], jev['diagnostics'])
        self.assertNotIn('budget_exceeded', jev['diagnostics'])
        self.assertTrue(2 <= len(self.calls) <= 3, len(self.calls))
        self.assertEqual((jev['packages'], jev['http_requests']), (len(self.calls), len(self.calls)))
        self.assertTrue(all(call['chars'] <= 24000 for call in self.calls))
        sent = [ident for call in self.calls for ident in call['ids']]
        self.assertEqual(len(sent), advisor.MANUAL_POOL)
        self.assertEqual(len(set(sent)), len(sent))
        self.assertEqual(set(jev['scores']), set(sent))
        self.assertEqual(result['records'][0]['id'], 'n15')

    def test_failed_package_keeps_local_order_without_retry(self):
        self.config('on')
        local, result = self.advise_long_pool(fail_on='n15')
        self.assertTrue(result['jev']['degraded'])
        self.assertEqual(result['jev']['scores'], {})
        self.assertEqual(result['records'], local['records'])
        self.assertEqual(result['jev']['packages'], len(self.calls))
        self.assertEqual(result['jev']['http_requests'], len(self.calls))
        self.assertEqual(sum(call['ids'].count('n15') for call in self.calls), 1)

    def test_pool_needing_more_than_three_packages_makes_no_call(self):
        AdvisorVault.config(self, mode='on', max_input_chars=6000)
        local, result = self.advise_long_pool()
        self.assertTrue(result['jev']['degraded'])
        self.assertIn('budget_exceeded', result['jev']['diagnostics'])
        self.assertFalse(self.calls)
        self.assertEqual(result['records'], local['records'])


class QuartzVault(AdvisorVault):
    """A note 'server' that every advisor path can quote."""

    quote = 'Quartz deploy rollback runs make rollback.'

    def setUp(self):
        super().setUp()
        steady_clock(self)

    def evidence(self):
        return [dict(record_id=self.row['id'], source_sha256=self.row['source_sha256'], quote=self.quote)]

    def paths(self):
        options = dict(project='quartz', transport=self.transport)
        proposal = dict(status='proposed', project='quartz', claim='Quartz rollback uses make rollback.',
                        evidence=self.evidence())
        claims = [dict(text='Quartz rollback uses make rollback.', citations=self.evidence())]
        return dict(
            context=lambda: advisor.advise_context(self.store, 'quartz deploy rollback', **options),
            review=lambda: advisor.review_candidate(self.store, proposal, **options),
            answer=lambda: advisor.verify_answer(self.store, claims, **options),
            memory=lambda: assess_memory(self.store, proposal, **options),
            auto_context=lambda: self.auto('quartz deploy rollback'))


class SecretsStayLocalTest(QuartzVault):
    """The scan reads the plain text of the whole note, not its JSON form or the window that is sent."""

    def test_no_explicit_path_sends_a_line_leading_secret(self):
        self.config(mode='on', timeout=10)
        text = f'# Sunucu notlari\n\n{self.quote}\npassword: {MARKER}\nQuartz deploy checks the tag first.\n'
        self.row = self.note('server', text, project='quartz')
        self.note('plain', 'Quartz deploy steps: push to main, the site server pulls.', project='quartz')
        self.assertEqual(redact(text, self.state)[1], 1)
        results = {}
        for path in ('context', 'review', 'answer', 'memory'):
            with self.subTest(path=path):
                results[path] = self.paths()[path]()
                self.assertNotIn(MARKER, self.sent())
        self.assertNotIn('server', self.sent_ids())
        # The note stays a local result; only the remote judgement leaves it out.
        self.assertIn('server', [r['id'] for r in results['context']['records']])
        self.assertIn('source_context_unavailable', results['review']['jev']['diagnostics'])
        self.assertEqual([(r['verdict'], r['diagnostics']) for r in results['answer']['claims']],
                         [('degraded', ['context_sensitive'])])
        self.assertIn('advisor_sensitive_or_invalid_input', results['memory']['diagnostics'])

    def test_other_line_leading_forms_are_caught_and_a_clean_note_is_still_judged(self):
        self.config(mode='on', timeout=10)
        forms = ('parola = ' + MARKER, 'password=\'' + MARKER + '\'', '\tpassword\t=\t' + MARKER,
                 'curl -u admin:' + MARKER + ' https://example.invalid')
        for i, form in enumerate(forms):
            self.note('form%d' % i, '# Sunucu\n\nQuartz deploy rollback notes.\n' + form + '\n', project='quartz')
        self.row = self.note('clean', '# Sunucu notlari\n\n' + self.quote + '\n', project='quartz')
        self.paths()['context']()
        self.assertEqual(self.sent_ids(), {'clean'})
        self.assertNotIn(MARKER, self.sent())

    def test_a_key_body_is_not_sent_without_the_header_that_marks_it(self):
        seed, body = b'synthetic', []  # base64 lines shaped like a PEM private key (not a real key)
        for _ in range(25):
            seed = hashlib.sha256(seed).digest()
            body.append(base64.b64encode(seed + hashlib.sha256(seed).digest()[:16]).decode()[:64])
        text = ('# Sunucu erisimi\n\n-----BEGIN RSA PRIVATE KEY-----\n' + '\n'.join(body)
                + '\n-----END RSA PRIVATE KEY-----\nDeploy geri alma komutu: quartz rollback calistir, '
                'quartz deploy etiketini kontrol et, quartz site geri alma tamam.\n')
        self.note('access', text, project='quartz')
        self.assertGreaterEqual(redact(text, self.state)[1], 1)
        query = 'quartz deploy geri alma site'

        client.set_mode(self.state, 'on', enable=['auto_context'])
        local = self.strict(query)
        self.assertEqual(self.auto(query, local), local)
        self.assertFalse(self.calls)
        rows = (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8').splitlines()
        self.assertEqual([json.loads(row)['outcome'] for row in rows], ['skipped_sensitive'])
        alone = advisor.advise_context(self.store, query, project='quartz', transport=self.transport)
        self.assertEqual([r['id'] for r in alone['records']], ['access'])
        self.assertEqual((alone['jev']['mode'], self.calls), ('on', []))

        self.note('plain', 'Quartz deploy steps: push to main, the site server pulls.', project='quartz')
        result = self.auto(query)
        self.assertEqual(self.sent_titles(), {'plain'})
        # The strict match is the user's own local result and stays delivered.
        self.assertIn('access', [r['id'] for r in result['records']])

        self.config(mode='on', timeout=10)
        advisor.advise_context(self.store, 'quartz deploy geri alma', project='quartz', transport=self.transport)
        self.assertEqual(self.sent_ids(), {'plain'})
        self.assertEqual([line for line in body if line[:40] in self.sent()], [])
        self.assertNotIn('Sunucu erisimi', self.sent())


class ChangedBetweenCheckAndDispatchTest(QuartzVault):
    """What was checked under one setting is never sent under another one."""

    def setUp(self):
        super().setUp()
        os.environ['GEMINI_API_KEY'] = 'synthetic-gemini'
        self.row = self.note('server', '# Sunucu\n\n' + self.quote + '\n', project='quartz')

    def switch_on(self):
        # Saving the setting again also keeps an earlier answer out of the cache.
        client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])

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
        self.assertTrue(reached)

    def assert_nothing_sent(self, change, undo=lambda: None):
        for path in self.paths():
            with self.subTest(path=path):
                self.switch_on()
                try:
                    self.run_with(change, path)
                finally:
                    undo()
                self.assertFalse(self.calls)
                # The same path sends when nothing changes, so it was the change that stopped it.
                self.switch_on()
                self.run_with(lambda: None, path)
                self.assertEqual(len(self.calls), 1)

    def guarded(self, checks, change):
        """advisor._source_guard, with `change` made during the check in the dispatch worker."""
        real = advisor._source_guard

        def guard(*args, **kwargs):
            check = real(*args, **kwargs)

            def run():
                checks.append(check())
                if len(checks) == 2:
                    change()
                return checks[-1]
            return run
        return guard

    def test_switching_on_during_a_review_never_sends_unscreened_evidence(self):
        self.row = self.note('local', f'# Sunucu\n\n{self.quote}\npassword: {MARKER}\n', project='quartz',
                             remote_allowed=False)
        for before in (dict(mode='off'), dict(mode='on', disable=['review'])):
            for provider in ('typesafe', 'google'):
                with self.subTest(before=before, provider=provider):
                    client.set_mode(self.state, **before)
                    self.run_with(
                        lambda: client.set_mode(self.state, 'shadow', provider=provider, enable=['review']), 'review')
                    self.assertFalse(self.calls)

    def test_a_provider_chosen_during_the_checks_gets_nothing_from_that_call(self):
        self.assert_nothing_sent(lambda: client.set_mode(self.state, 'on', provider='google'))

    def test_a_change_during_the_last_source_check_still_stops_the_request(self):
        switch = self.state / 'jev.disabled'
        changes = dict(off=lambda: client.set_mode(self.state, 'off'),
                       provider=lambda: client.set_mode(self.state, 'on', provider='google'),
                       kill_switch=lambda: switch.write_text(''))
        evaluate = client.evaluate
        for path in self.paths():
            for name, change in changes.items():
                with self.subTest(path=path, change=name):
                    switch.unlink(missing_ok=True)
                    self.switch_on()
                    checks, results = [], []
                    guard = self.guarded(checks, change)

                    def keeping(*args, **kwargs):
                        results.append(evaluate(*args, **kwargs))
                        return results[-1]
                    with patch.object(advisor, '_source_guard', guard), \
                            patch('beyin_v3_memory_assessment._source_guard', guard), \
                            patch.object(client, 'evaluate', keeping):
                        self.paths()[path]()
                    self.assertEqual(checks, [True, True])
                    self.assertFalse(self.calls)
                    self.assertEqual([(r['diagnostics'], r['network_requests'], r['http_requests']) for r in results],
                                     [(['configuration_changed'], 0, 0)])

    def test_a_key_file_changed_during_the_last_source_check_stops_the_request(self):
        keyfile = self.state / 'keys.env'
        address = 'TYPESAFE_BASE_URL=https://a.invalid\nTYPESAFE_API_KEY='
        for name, change in (('address', lambda: keyfile.write_text('TYPESAFE_BASE_URL=https://b.invalid')),
                             ('key', lambda: keyfile.write_text(address + 'other')),
                             ('removed', keyfile.unlink), ('nothing', lambda: None)):
            with self.subTest(change=name), patch.dict(os.environ):
                del os.environ['TYPESAFE_API_KEY']
                keyfile.write_text(address + 'synthetic-key')
                self.config(mode='on', env_file=str(keyfile))
                self.calls.clear()
                with patch.object(advisor, '_source_guard', self.guarded([], change)):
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
        self.config(mode='on', max_input_chars=6000)
        self.run_with(lambda: None, 'context')
        self.assertGreater(len(self.calls), 1)
        self.run_with(lambda: client.set_mode(self.state, 'on', provider='google'), 'context')
        self.assertFalse(self.calls)

    def test_a_folder_rule_written_during_the_checks_is_honoured(self):
        policy = self.vault / '.beyin-remote.json'
        for text in ('{"local_only_files": ["server.md"]}', '{broken'):
            with self.subTest(text=text):
                self.assert_nothing_sent(lambda: policy.write_text(text, encoding='utf-8'), policy.unlink)

    def test_a_note_edited_during_the_checks_is_not_sent(self):
        source = self.vault / 'server.md'
        original = source.read_bytes()
        self.assert_nothing_sent(lambda: source.write_bytes(b'---\nremote_allowed: false\n---\n' + original),
                                 lambda: source.write_bytes(original))

    def test_a_permission_changed_only_in_the_index_is_honoured(self):
        # update_task leaves the Markdown file, and so its hash, as it was.
        def update(change):
            row = next(r for r in self.store._records() if r['id'] == 'server')
            self.store.update_task('server', row['revision'], change)
        open_again = dict(remote_allowed=True, sensitivity='internal', visibility='internal', project='quartz')
        for change in (dict(remote_allowed=False), dict(sensitivity='sensitive'), dict(visibility='private'),
                       dict(project='elsewhere')):  # still sendable, but no longer in the scope that was asked
            with self.subTest(change=change):
                self.assert_nothing_sent(lambda: update(change), lambda: update(open_again))

    def test_a_row_rewritten_under_the_same_revision_is_honoured(self):
        def rewrite(allowed):
            with self.store._connect() as db:
                [payload] = db.execute("SELECT payload FROM records WHERE id='server'").fetchone()
                db.execute("UPDATE records SET payload=? WHERE id='server'",
                           (json.dumps(dict(json.loads(payload), remote_allowed=allowed)),))
        self.assert_nothing_sent(lambda: rewrite(False), lambda: rewrite(True))

    def test_a_local_only_neighbour_does_not_stop_the_notes_that_may_be_sent(self):
        self.note('home', 'Quartz deploy rollback at home.', project='quartz')
        (self.vault / '.beyin-remote.json').write_text('{"local_only_files": ["home.md"]}', encoding='utf-8')
        self.switch_on()
        for path in ('context', 'auto_context'):
            with self.subTest(path=path):
                self.run_with(lambda: None, path)
                self.assertEqual(len(self.calls), 1)
                self.assertNotIn('at home', self.sent())


@contextmanager
def full_passes(store):
    """The queries that read the whole index for eligibility, which the hook path must not do."""
    real, passes = store._retrieve, []

    def spy(query, *args, **kwargs):
        if kwargs.get('limit') == 100000:
            passes.append(query)
        return real(query, *args, **kwargs)
    with patch.object(store, '_retrieve', side_effect=spy):
        yield passes


class AutoContextBudgetTest(AdvisorVault):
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
        local = self.strict(QUERY)
        with self.slow_candidates(3.0):
            started = time.monotonic()
            result = self.auto(QUERY, local, timeout_cap=0.8)
            elapsed = time.monotonic() - started
        self.assertFalse(self.calls, 'the provider was asked after the hook budget was spent')
        self.assertEqual(result, local)
        # A slow local scan is abandoned at the budget, not waited for (generous for loaded runners).
        self.assertLess(elapsed, 2.5)

    def test_provider_wait_is_what_local_work_left_of_the_cap(self):
        waits = []

        def transport(url, body, key, timeout):
            waits.append(timeout)
            return jev_answers(body)
        with self.slow_candidates(0.5):
            self.auto(QUERY, transport=transport, timeout_cap=3.0)
        self.assertEqual(len(waits), 1)
        self.assertLessEqual(waits[0], 2.5)

    def test_no_full_index_eligibility_pass_on_the_hook_path(self):
        local = self.strict(QUERY)
        with full_passes(self.store) as passes:
            self.auto(QUERY, local)
        self.assertEqual((len(self.calls), passes), (1, []))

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


class HomepageStaysOnTheBudgetPathTest(unittest.TestCase):
    """A workspace homepage among the involved records must not bring back a full-index pass."""

    transport, auto, strict = AdvisorVault.transport, AdvisorVault.auto, AdvisorVault.strict
    sent_titles = AdvisorVault.sent_titles

    def setUp(self):
        from beyin_v3_homepages import create
        from beyin_v3_sync import SyncEngine
        start_env(self)
        unhurried_advisor(self, advisor)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name) / 'vault'
        self.vault.mkdir()
        engine = SyncEngine(self.vault, Path(tmp.name) / 'state')
        self.store = engine.store
        self.addCleanup(self.store.close)
        engine.note_create('notes/source.md', 'Quartz deploy rollback date.', {
            'id': 'appointment', 'project': 'quartz', 'facts': {'date': '2026-12-01'}})
        create(engine, {'source': 'notes/Home.md', 'expected_sha256': None,
                        'title': 'Quartz deploy rollback dashboard', 'project': 'quartz',
                        'selections': [{'source': 'notes/source.md', 'fields': [
                            {'field': 'facts.date', 'label': 'Quartz rollback date', 'editable': False}]}]})
        self.page = next(r for r in self.store._records() if r['source'] == 'notes/Home.md')
        self.assertTrue(self.store._homepage_dependent([self.page]))
        client.set_mode(self.store.state_dir, 'on', enable=['auto_context'])
        self.calls = []

    def test_homepage_strict_hit_makes_no_full_index_pass(self):
        query = 'quartz deploy rollback dashboard date'
        local = self.strict(query)
        self.assertIn(self.page['id'], [r['id'] for r in local['records']])
        with full_passes(self.store) as passes:
            self.auto(query, local)
        # The homepage was judged, so the guard and the re-checks after the answer ran on it.
        self.assertEqual((len(self.calls), passes), (1, []))
        self.assertIn('Quartz deploy rollback dashboard', self.sent_titles())

    def test_lookup_by_ids_matches_the_full_pass_for_a_homepage(self):
        ids = {self.page['id'], 'appointment'}
        source = self.vault / 'notes/source.md'
        cases = [('valid', lambda: None),
                 ('changed dependency', lambda: source.write_bytes(source.read_bytes() + b'\nchanged\n')),
                 ('missing dependency', source.unlink)]
        for name, change in cases:
            change()
            for project in (None, 'quartz'):
                with self.subTest(name, project=project):
                    full = advisor._eligible(self.store, project)
                    narrow = advisor._eligible(self.store, project, ids=ids)
                    self.assertEqual(narrow, {k: v for k, v in full.items() if k in ids})
                    self.assertEqual(self.page['id'] in narrow, name == 'valid')


class SecretScanKeepsTheBudgetTest(AdvisorVault):
    """The whole-note secret scan grows with note length, so it runs under the hook's deadline."""

    query = 'how does the quartz deploy rollback pipeline work here'

    def setUp(self):
        super().setUp()
        filler = '\n'.join('Quartz deploy rollback transcript line %d about the site.' % i for i in range(60))
        self.texts = {}
        for i in range(10):
            ident = 'transcript%d' % i
            self.texts[ident] = '# Transcript %d\n\nquartz deploy rollback pipeline notes\n' % i + filler
            self.note(ident, self.texts[ident])
        client.set_mode(self.state, 'on', enable=['auto_context'])

    def scans(self, delay=0.0):
        """Count the scanner's reads of each note, optionally as slow as a long note under load."""
        real, counts = advisor.redact, {}

        def counting(text, state, **kwargs):
            for ident, body in self.texts.items():
                if text.startswith(body):
                    counts[ident] = counts.get(ident, 0) + 1
            if delay and text.startswith('# Transcript'):
                time.sleep(delay)
            return real(text, state, **kwargs)
        return patch.object(advisor, 'redact', side_effect=counting), counts

    def test_each_note_is_scanned_once(self):
        local = self.strict(self.query)
        spy, counts = self.scans()
        with spy:
            self.auto(self.query, local, timeout_cap=30.0)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(counts)
        self.assertEqual({ident: n for ident, n in counts.items() if n != 1}, {})

    def test_slow_secret_scans_end_at_the_budget_and_nothing_unscanned_is_sent(self):
        local = self.strict(self.query)
        spy, counts = self.scans(delay=0.5)
        with spy:
            started = time.monotonic()
            result = self.auto(self.query, local, timeout_cap=1.0)
            elapsed = time.monotonic() - started
        self.assertFalse(self.calls, 'the provider was asked after the hook budget was spent')
        self.assertEqual(result, local)
        # Ten scans of 0.5 s each are not waited for (generous for loaded runners).
        self.assertLess(elapsed, 2.5)
        # The abandoned selection stops at its next step instead of scanning the whole pool.
        time.sleep(1.0)
        self.assertLessEqual(sum(counts.values()), 4)


class UnscoredStrictRankTest(AdvisorVault):
    """A strict match that may not be sent has no score: it keeps its local place, never rank 0."""

    query = 'quartz deploy pipeline steps'
    secret = 'sk-' + 'b' * 40

    def setUp(self):
        super().setUp()
        self.scores = {'topical': 0.95}
        indexing = patch.object(passage, 'BUILD_SECONDS', 60)
        indexing.start()
        self.addCleanup(indexing.stop)
        client.set_mode(self.state, 'on', enable=('auto_context',))

    def scored(self, ident, score, text):
        self.note(ident, text)
        self.scores[ident] = score

    def transport(self, url, body, key, timeout):
        self.calls.append(body)
        titles = {name: note['title'] for name, note in body['state']['notes'].items()}
        return {'answers': {name: {'type': 'noul', 'noul': self.scores[title]}
                            for name, title in dict(titles, topical='topical').items()},
                'usage': {'input_tokens': 256}}

    def deliver(self, *unsent):
        """Local and delivered ids of one turn; the `unsent` notes are strict matches that stay local."""
        local = self.strict(self.query)
        result = self.auto(self.query, local, budget_chars=8000)
        found = [r['id'] for r in local['records'] if r['id'] in unsent]
        self.assertEqual(sorted(found), sorted(unsent))
        self.assertTrue(self.sent_titles().isdisjoint(unsent))
        self.assertNotIn(self.secret, self.sent())
        return found, [r['id'] for r in result['records']], result['jev']

    def test_secret_withheld_strict_record_is_interleaved_not_evicted_at_zero(self):
        self.note('s_secret', f'Quartz deploy pipeline steps token {self.secret}.')
        for i, score in enumerate((0.92, 0.85, 0.80, 0.75), start=1):
            self.scored(f's{i}', score, f'Quartz deploy pipeline steps note {i}.')
        # Two loose matches (one shared word only) rescued above AUTO_RESCUE.
        self.scored('l1', 0.90, 'Undo a previous release and deploy safely.')
        self.scored('l2', 0.82, 'Check rollback health and deploy again.')
        _local, delivered, jev = self.deliver('s_secret')
        self.assertEqual(delivered, ['s1', 's_secret', 'l1', 's2', 'l2'])
        self.assertEqual((jev['added'], jev['dropped']), (2, 2))

    def test_policy_local_and_secret_withheld_strict_records_keep_strict_order(self):
        self.note('s_policy', 'Quartz deploy pipeline steps policy local note.', remote_allowed=False)
        self.note('s_secret', f'Quartz deploy pipeline steps secret note {self.secret}.')
        for i, score in enumerate((0.94, 0.88, 0.81), start=1):
            self.scored(f's{i}', score, f'Quartz deploy pipeline steps remote {i}.')
        self.scored('l1', 0.91, 'Rollback guide before you deploy.')
        self.scored('l2', 0.84, 'Verify health before you deploy.')
        (first, second), delivered, _jev = self.deliver('s_policy', 's_secret')
        self.assertEqual(delivered, ['s1', first, 'l1', second, 's2'])

    def test_gate_failure_keeps_secret_withheld_strict_record(self):
        self.note('s_secret', f'Quartz deploy pipeline steps key {self.secret}.')
        self.scored('s1', 0.9, 'Quartz deploy pipeline steps remote one.')
        self.scored('s2', 0.8, 'Quartz deploy pipeline steps remote two.')
        self.scores['topical'] = 0.05
        _local, delivered, jev = self.deliver('s_secret')
        self.assertEqual(delivered, ['s_secret'])
        self.assertEqual(jev, {'dropped': 2, 'added': 0})


class InstalledAdvisorTest(unittest.TestCase):
    def test_installed_cli_keeps_local_default_and_reviews_without_writing_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            vault = root / 'vault'
            vault.mkdir()
            env = isolated_env(root / 'home')
            installed = install(vault, root / 'state', env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            source = vault / 'notes' / 'demo.md'
            source.parent.mkdir(exist_ok=True)
            source.write_text('---\n{"id":"demo-note","project":"demo","visibility":"internal"}\n---\n'
                              'Use short demo notes.\n', encoding='utf-8')
            before = source.read_bytes()

            def run(*args, runner=run_python):
                output = runner(vault / 'beyin.py', [*args, '--project', 'demo', '--json'], vault, env)
                self.assertEqual(output.returncode, 0, output.stderr)
                self.assertEqual(source.read_bytes(), before)
                return json.loads(output.stdout)

            local = run('context', 'short demo notes', runner=run_here)
            self.assertNotIn('jev', local)
            advised = run('context', 'short demo notes', '--jev')
            self.assertEqual(advised['records'], local['records'])
            self.assertEqual(advised['jev']['mode'], 'off')
            rec = local['records'][0]
            evidence = [dict(record_id=rec['id'], source_sha256=rec['source_sha256'], quote='Use short demo notes.')]
            proposal, claims = root / 'proposal.json', root / 'claims.json'
            proposal.write_text(json.dumps(dict(status='proposed', project='demo', claim='Use short demo notes.',
                                                evidence=evidence)), encoding='utf-8')
            claims.write_text(json.dumps([dict(text='Use short demo notes.', citations=evidence)]), encoding='utf-8')
            review = run('jev-review', '--file', str(proposal))
            self.assertEqual((review['memory_written'], review['approved']), (False, False))
            checked = run('jev-answer', '--file', str(claims))
            self.assertEqual(checked['claims'][0]['verdict'], 'uncertain')
            self.assertTrue(checked['claims'][0]['mechanical_verified'])
            self.assertFalse(checked['memory_written'])
            # Set-Content -Encoding UTF8 in Windows PowerShell 5.1 starts the file with a BOM.
            for path in (proposal, claims):
                path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
            review = run('jev-review', '--file', str(proposal), runner=run_here)
            self.assertEqual(review['status'], 'advisory_only')
            self.assertTrue(run('jev-memory', '--file', str(proposal))['mechanical_verified'])
            checked = run('jev-answer', '--file', str(claims), runner=run_here)
            self.assertTrue(checked['claims'][0]['mechanical_verified'])


if __name__ == '__main__':
    unittest.main()
