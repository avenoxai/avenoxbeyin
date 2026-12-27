"""Check what actually leaves the vault, including changes during dispatch."""
import base64
import hashlib
import json
import os
import threading
import time
import unittest
from unittest.mock import patch

from v3_jev_auto_context_test import StoreCase, advisor, client
from v3_jev_openrouter_test import decisions_answer
from beyin_v3_memory_assessment import assess_memory
from beyin_v3_secrets import redact

MARKER = 'hunter2Hunter2X9q'  # a harmless value the product's own scanner recognizes
QUERY = 'how do we deploy the quartz site'

def _key_body():
    """Deterministic base64 lines shaped like a PEM private key body (not a real key)."""
    seed, lines = b'synthetic', []
    for _ in range(25):
        seed = hashlib.sha256(seed).digest()
        lines.append(base64.b64encode(seed + hashlib.sha256(seed).digest()[:16]).decode()[:64])
    return lines

class GateCase(StoreCase):
    note = StoreCase.record

    def transport(self, url, body, key, timeout):
        self.calls.append((body, timeout))
        return {'answers': {k: decisions_answer(q) for k, q in body['questions'].items()}}

    def sent(self):
        return json.dumps([body for body, _timeout in self.calls], ensure_ascii=False)

class SourceCase(GateCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(client, 'time', wraps=time)).monotonic.return_value = 1.0
        self.quote = 'Quartz deploy rollback runs make rollback.'

    def evidence(self):
        return [dict(record_id=self.row['id'], source_sha256=self.row['source_sha256'], quote=self.quote)]

    def proposal(self):
        return dict(status='proposed', project='quartz', claim='Quartz rollback uses make rollback.', evidence=self.evidence())

    def paths(self):
        claims = [dict(text='Quartz rollback uses make rollback.', citations=self.evidence())]
        return dict(
            context=lambda: advisor.advise_context(self.store, 'quartz deploy rollback', project='quartz', transport=self.transport),
            review=lambda: advisor.review_candidate(self.store, self.proposal(), project='quartz', transport=self.transport),
            answer=lambda: advisor.verify_answer(self.store, claims, project='quartz', transport=self.transport),
            memory=lambda: assess_memory(self.store, self.proposal(), project='quartz', transport=self.transport),
            auto_context=lambda: self.filtered('quartz deploy rollback'))

class ExplicitPathsScanPlainTextTest(SourceCase):
    def setUp(self):
        super().setUp()
        self.config()
        self.text = '# Sunucu notlari\n\n' + self.quote + '\npassword: ' + MARKER + '\nQuartz deploy checks the tag first.\n'
        self.row = self.note('server', self.text, project='quartz')
        self.other = self.note('plain', 'Quartz deploy steps: push to main, the site server pulls.', project='quartz')
        self.assertEqual(redact(self.text, self.state)[1], 1)

    def test_line_leading_secret_never_leaves_the_vault(self):
        paths = self.paths()
        result = paths['context']()
        self.assertIn('server', self.ids(result))
        self.assertNotIn('server', [c['id'] for body, _ in self.calls for c in body['state']['candidates']])
        claim, = paths['answer']()['claims']
        self.assertEqual((claim['verdict'], claim['diagnostics']), ('degraded', ['context_sensitive']))
        self.assertIn('source_context_unavailable', paths['review']()['jev']['diagnostics'])
        self.assertIn('advisor_sensitive_or_invalid_input', paths['memory']()['diagnostics'])
        self.assertNotIn(MARKER, self.sent())

    def test_other_line_leading_forms_are_caught_as_well(self):
        forms = ('parola = ' + MARKER, 'password=\'' + MARKER + '\'', '\tpassword\t=\t' + MARKER,
                 'curl -u admin:' + MARKER + ' https://example.invalid')
        for i, form in enumerate(forms):
            with self.subTest(form=form):
                text = '# Sunucu\n\nQuartz deploy rollback notes.\n' + form + '\n'
                self.note('form%d' % i, text, project='quartz')
                self.calls.clear()
                self.paths()['context']()
                self.assertNotIn(MARKER, self.sent())

    def test_a_clean_note_is_still_judged(self):
        self.note('clean', '# Sunucu notlari\n\n' + self.quote + '\nQuartz deploy checks the tag first.\n',
                  project='quartz')
        self.paths()['context']()
        sent_ids = {c['id'] for body, _t in self.calls for c in body['state']['candidates']}
        self.assertEqual(sent_ids, {'clean', 'plain'})

class SendabilityUsesTheWholeRecordTest(SourceCase):
    def setUp(self):
        super().setUp()
        self.config()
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
        advisor.advise_context(self.store, 'quartz deploy geri alma', project='quartz', transport=self.transport)
        self.assertEqual(self.leaked_lines(), [])
        self.assertNotIn('Sunucu erisimi', self.sent())

    def test_auto_context_does_not_send_a_record_that_holds_a_secret(self):
        self.config()
        self.note('plain', 'Quartz deploy steps: push to main, the site server pulls.')
        local = self.local('quartz deploy geri alma site')
        self.assertIn('access', [r['id'] for r in local['records']])
        result = self.filtered('quartz deploy geri alma site', local)
        self.assertEqual(self.leaked_lines(), [])
        self.assertNotIn('Sunucu erisimi', self.sent())
        self.assertNotIn('access', [n['title'] for body, _t in self.calls for n in body['state']['notes'].values()])
        self.assertIn('access', [r['id'] for r in result['records']])

    def test_auto_context_keeps_the_skip_record_when_nothing_is_sendable(self):
        self.config()
        local = self.local('quartz deploy geri alma site')
        result = self.filtered('quartz deploy geri alma site', local)
        self.assertEqual(result, local)
        self.assertFalse(self.calls)
        self.assertEqual([row['outcome'] for row in self.log()], ['skipped_sensitive'])

class BudgetCase(GateCase):
    def check_work(self, query):
        local = self.local(query)
        with patch.object(self.store, '_eligible', wraps=self.store._eligible) as eligible:
            self.filtered(query, local)
        self.assertEqual(len(self.calls), 1)
        for call in eligible.call_args_list:
            self.assertIsNotNone(call.kwargs.get('records'), 'scanned the whole index')
        return local

class AutoContextBudgetTest(BudgetCase):
    def setUp(self):
        super().setUp()
        self.note('deploy', 'Quartz deploy steps: push to main, the site server pulls.')
        self.note('pricing', 'Quartz pricing: deploy the yearly plan at ninety dollars.')
        self.note('rollback', 'Undo a release: revert the previous commit, then deploy again.')
        self.config()

    def test_local_work_uses_the_provider_budget(self):
        local = self.local(QUERY)
        real = self.store.candidates
        for spent in (4, 0.5):
            with self.subTest(spent=spent), patch.object(advisor, 'time', wraps=time) as clock:
                clock.monotonic.return_value = 100

                def candidates(*args, **kwargs):
                    clock.monotonic.return_value = 100 + spent
                    return real(*args, **kwargs)

                with patch.object(self.store, 'candidates', candidates):
                    result = self.filtered(QUERY, local, timeout_cap=3)
                if spent > 3:
                    self.assertFalse(self.calls)
                    self.assertEqual(result, local)
                else:
                    self.assertEqual(len(self.calls), 1)
                    self.assertLessEqual(self.calls[0][1], 3 - spent)

    def test_auto_context_does_not_rescan_or_send_ineligible_records(self):
        for name, fields in [('private', dict(visibility='private')), ('old', {}), ('new', dict(supersedes=['old'])),
                             ('done', dict(status='archived')), ('stale', {})]:
            self.note(name, f'Quartz deploy {name}.', **fields)
        (self.vault / 'stale.md').write_text('changed on disk', encoding='utf-8')
        self.check_work(QUERY)
        self.assertIn('new', self.sent_titles())
        self.assertTrue({'private', 'old', 'done', 'stale'}.isdisjoint(self.sent_titles()))

class ChangedBetweenCheckAndDispatchTest(SourceCase):
    def setUp(self):
        super().setUp()
        os.environ['GEMINI_API_KEY'] = 'synthetic-gemini'
        self.row = self.note('server', '# Sunucu\n\n' + self.quote + '\n', project='quartz')

    def run_with(self, change, path):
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

    def test_only_an_unchanged_provider_can_receive_the_request(self):
        for path in self.paths():
            for switch in (True, False):
                with self.subTest(path=path, switch=switch):
                    client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
                    change = lambda: client.set_mode(self.state, 'on', provider='google')
                    self.assertTrue(self.run_with(change if switch else lambda: None, path))
                    self.assertEqual(len(self.calls), int(not switch))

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

    def dispatch(self, path, change):
        self.calls.clear()
        checks, results = [], []
        real, evaluate = advisor._source_guard, client.evaluate

        def guard(*args, **kwargs):
            check = real(*args, **kwargs)

            def run():
                checks.append(check())
                if len(checks) == 2:  # the last check, in the dispatch worker
                    change()
                return checks[-1]
            return run

        def capture(*args, **kwargs):
            results.append(evaluate(*args, **kwargs))
            return results[-1]

        with patch.object(advisor, '_source_guard', guard), \
                patch('beyin_v3_memory_assessment._source_guard', guard), patch.object(client, 'evaluate', capture):
            self.paths()[path]()
        self.assertEqual(checks, [True, True])
        result, = results
        return result

    def test_a_change_during_the_last_source_check_still_stops_the_request(self):
        changes = dict(off=lambda: client.set_mode(self.state, 'off'),
                       provider=lambda: client.set_mode(self.state, 'on', provider='google'),
                       kill_switch=lambda: (self.state / 'jev.disabled').write_text(''))
        for path in self.paths():
            for name, change in changes.items():
                with self.subTest(path=path, change=name):
                    (self.state / 'jev.disabled').unlink(missing_ok=True)
                    client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
                    result = self.dispatch(path, change)
                    self.assertFalse(self.calls)
                    self.assertEqual((result['diagnostics'], result['network_requests'], result['http_requests']),
                                     (['configuration_changed'], 0, 0))
        (self.state / 'jev.disabled').unlink(missing_ok=True)

    def test_a_key_file_changed_during_the_last_source_check_stops_the_request(self):
        keyfile = self.state / 'keys.env'
        for name, change in (('address', lambda: keyfile.write_text('TYPESAFE_BASE_URL=https://b.invalid')),
                             ('key', lambda: keyfile.write_text('TYPESAFE_BASE_URL=https://a.invalid\nTYPESAFE_API_KEY=other')),
                             ('removed', keyfile.unlink), ('nothing', lambda: None)):
            with self.subTest(change=name), patch.dict(os.environ):
                del os.environ['TYPESAFE_API_KEY']
                keyfile.write_text('TYPESAFE_BASE_URL=https://a.invalid\nTYPESAFE_API_KEY=synthetic-key')
                (self.state / 'jev.json').write_text(json.dumps(dict(mode='on', env_file=str(keyfile))), encoding='utf-8')
                result = self.dispatch('context', change)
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

    def blocked_on_all_paths(self, change, restore):
        for path in self.paths():
            with self.subTest(path=path):
                client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
                try:
                    self.assertTrue(self.run_with(change, path))
                    self.assertFalse(self.calls)
                finally:
                    restore()

    def test_policy_or_note_changed_before_dispatch(self):
        policy = self.vault / '.beyin-remote.json'
        for text in ('{"local_only_files": ["server.md"]}', '{broken'):
            self.blocked_on_all_paths(lambda: policy.write_text(text, encoding='utf-8'), policy.unlink)
        source = self.vault / 'server.md'
        original = source.read_bytes()
        hidden = b'---\nremote_allowed: false\n---\n' + original
        self.blocked_on_all_paths(lambda: source.write_bytes(hidden), lambda: source.write_bytes(original))

    def test_a_permission_changed_only_in_the_index_is_honoured(self):
        def update(change):
            row = next(r for r in self.store._records() if r['id'] == 'server')
            self.store.update_task('server', row['revision'], change)
        for change in (dict(remote_allowed=False), dict(sensitivity='sensitive'), dict(visibility='private'),
                       dict(project='elsewhere')):
            with self.subTest(change=change):
                restore = dict(remote_allowed=True, sensitivity='internal', visibility='internal', project='quartz')
                self.blocked_on_all_paths(lambda: update(change), lambda: update(restore))

    def test_a_row_rewritten_under_the_same_revision_is_honoured(self):
        def write(value):
            with self.store._connect() as db:
                db.execute("UPDATE records SET payload=? WHERE id='server'", (value,))
        with self.store._connect() as db:
            original, = db.execute("SELECT payload FROM records WHERE id='server'").fetchone()
        hidden = json.dumps(dict(json.loads(original), remote_allowed=False))
        self.blocked_on_all_paths(lambda: write(hidden), lambda: write(original))

    def test_a_local_only_neighbour_does_not_stop_the_notes_that_may_be_sent(self):
        self.note('home', 'Quartz deploy rollback at home.', project='quartz')
        (self.vault / '.beyin-remote.json').write_text('{"local_only_files": ["home.md"]}', encoding='utf-8')
        client.set_mode(self.state, 'on', provider='typesafe', enable=['auto_context'])
        for path in ('context', 'auto_context'):
            with self.subTest(path=path):
                self.assertTrue(self.run_with(lambda: None, path))
                self.assertEqual(len(self.calls), 1)
                self.assertNotIn('at home', self.sent())

class HomepageStaysOnTheBudgetPathTest(BudgetCase):
    QUERY = 'quartz deploy rollback dashboard date'

    def setUp(self):
        from beyin_v3_homepages import create
        from beyin_v3_sync import SyncEngine
        super().setUp()
        self.store.close()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.engine.note_create('notes/source.md', 'Quartz deploy rollback date.', {
            'id': 'appointment', 'project': 'quartz', 'facts': {'date': '2026-12-01'}})
        create(self.engine, {'source': 'notes/Home.md', 'expected_sha256': None,
                             'title': 'Quartz deploy rollback dashboard', 'project': 'quartz',
                             'selections': [{'source': 'notes/source.md', 'fields': [
                                 {'field': 'facts.date', 'label': 'Quartz rollback date', 'editable': False}]}]})
        self.store = self.engine.store
        self.page = next(r for r in self.store._records() if r['source'] == 'notes/Home.md')
        self.config()

    def test_homepage_strict_hit_makes_no_full_index_pass(self):
        self.assertIn(self.page['id'], self.ids(self.check_work(self.QUERY)))
        self.assertIn('Quartz deploy rollback dashboard', self.sent_titles())

        # Stale source must also stop the card when the homepage still matches.
        (self.vault / 'notes/source.md').unlink()
        self.calls.clear()
        self.filtered(self.QUERY)
        self.assertNotIn('Quartz deploy rollback dashboard', self.sent_titles())

class SecretScanKeepsTheBudgetTest(GateCase):
    def setUp(self):
        super().setUp()
        filler = '\n'.join('Quartz deploy rollback transcript line %d about the site.' % i for i in range(300))
        self.texts = {}
        for i in range(10):
            ident = 'transcript%d' % i
            self.texts[ident] = '# Transcript %d\n\nquartz deploy rollback pipeline notes\n' % i + filler
            self.note(ident, self.texts[ident])
        self.config()
        self.query = 'how does the quartz deploy rollback pipeline work here'

    def test_each_note_is_scanned_once(self):
        local = self.local(self.query)
        with patch.object(advisor, 'redact', wraps=advisor.redact) as redact_calls:
            self.filtered(self.query, local, timeout_cap=30)
        self.assertEqual(len(self.calls), 1)
        scanned = [call.args[0] for call in redact_calls.call_args_list]
        counts = [sum(t.startswith(body) for t in scanned) for body in self.texts.values()]
        self.assertEqual(max(counts), 1)

    def test_slow_scan_returns_local_and_stops_before_the_next_note(self):
        local = self.local(self.query)
        release, workers = threading.Event(), []
        real = advisor.redact

        def slow(text, *args, **kwargs):
            if any(text.startswith(body) for body in self.texts.values()):
                workers.append(threading.current_thread())
                if not release.wait(10):
                    workers.append(None)  # caller waited for the scan, past the deadline
            return real(text, *args, **kwargs)

        with patch.object(advisor, 'redact', slow):
            try:
                self.assertEqual(self.filtered(self.query, local, timeout_cap=1), local)
            finally:
                release.set()
                if workers and workers[0] is not threading.current_thread():
                    workers[0].join(10)
        self.assertEqual(len(workers), 1)
        self.assertFalse(workers[0].is_alive())
        self.assertFalse(self.calls)


class CleanNotesAreRememberedTest(GateCase):
    """What a scan of the whole note found holds until the note, the rules or the user's literals change."""

    TEXT = 'Quartz deploy rollback runs make rollback on the site server.'

    def setUp(self):
        super().setUp()
        self.runbook = self.note('runbook', self.TEXT)
        self.note('leaky', 'Quartz deploy rollback notes.\n\npassword: ' + MARKER)
        self.config()
        self.file = self.state / 'jev-clean-notes.txt'
        self.asked = 0

    def change(self, text):
        (self.vault / 'runbook.md').write_text(text, encoding='utf-8')
        self.runbook = self.store.update_task('runbook', self.runbook['revision'], dict(text=text))

    def ask(self):
        """The whole notes scanned for one question, and what was sent for it."""
        self.calls.clear()
        self.asked += 1  # an answered question would come from the score cache
        with patch.object(advisor, 'redact', wraps=advisor.redact) as scan:
            self.filtered('how do we run the quartz deploy rollback %d' % self.asked, timeout_cap=30)
        whole = {r['id']: advisor._scan_text(r) for r in self.store._records()}
        texts = [call.args[0] for call in scan.call_args_list]
        self.assertNotIn(MARKER, self.sent())
        return sorted(ident for ident, text in whole.items() if text in texts), self.sent()

    def test_a_clean_note_is_scanned_once_and_one_with_a_secret_every_time(self):
        self.assertEqual(self.ask()[0], ['leaky', 'runbook'])
        for _ in range(2):
            scanned, sent = self.ask()
            self.assertEqual(scanned, ['leaky'])
            self.assertIn('make rollback', sent)
        kept = self.file.read_text(encoding='ascii').split()
        self.assertEqual([len(digest) for digest in kept], [64])  # the clean one; no text, name or verdict
        if os.name == 'posix':
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)

    def test_a_secret_added_to_a_clean_note_is_found(self):
        self.ask()
        self.change(self.TEXT + '\n\npassword: ' + MARKER)
        scanned, sent = self.ask()
        self.assertEqual(scanned, ['leaky', 'runbook'])
        self.assertNotIn('make rollback', sent)

    def test_a_new_literal_of_the_user_reads_every_note_again(self):
        self.ask()
        patterns = self.state / 'secret-patterns.txt'
        patterns.write_text('site server\n', encoding='utf-8')
        scanned, sent = self.ask()
        self.assertEqual(scanned, ['leaky', 'runbook'])
        self.assertNotIn('make rollback', sent)
        patterns.write_text('abc\n', encoding='utf-8')  # too short: the list is invalid, nothing may leave
        self.assertNotIn('make rollback', self.ask()[1])
        self.assertTrue(advisor._NoteScan(self.store).holds_secret(self.runbook))

    def test_other_rules_or_another_python_read_every_note_again(self):
        self.ask()
        for change in (patch.object(advisor, 'RULES_SHA256', '0' * 64), patch.object(advisor.sys, 'version', '4.0')):
            with change:
                self.assertEqual(self.ask()[0], ['leaky', 'runbook'])

    def test_a_damaged_or_unusable_file_means_scanning_again(self):
        self.ask()
        whole = self.file.read_bytes()
        for damaged in (whole[:40], b'\xff\x00' + whole, b'', whole.replace(whole[:1], b'x')):
            with self.subTest(damaged=damaged[:8]):
                self.file.write_bytes(damaged)
                self.assertEqual(self.ask()[0], ['leaky', 'runbook'])
                self.assertEqual(self.ask()[0], ['leaky'])
        self.file.unlink()
        self.file.mkdir()
        for _ in range(2):
            scanned, sent = self.ask()
            self.assertEqual(scanned, ['leaky', 'runbook'])
            self.assertIn('make rollback', sent)

    def test_the_file_stays_small(self):
        with patch.object(advisor, 'CLEAN_LIMIT', 3):
            for i in range(5):
                self.change(self.TEXT + ' Step %d.' % i)
                self.ask()
            self.assertEqual(len(self.file.read_text(encoding='ascii').split()), 3)
            self.assertEqual(self.ask()[0], ['leaky'])  # the newest are kept

    def test_what_was_scanned_before_the_time_ran_out_is_kept(self):
        for i in range(3):
            self.note('extra%d' % i, 'Quartz deploy rollback extra %d.' % i)
        real, done = advisor.redact, []

        def slow(text, *args, **kwargs):
            if done:
                raise advisor._OutOfTime
            done.append(text)
            return real(text, *args, **kwargs)

        with patch.object(advisor, 'redact', slow):
            self.filtered('how do we run the quartz deploy rollback', timeout_cap=30)
        self.assertEqual(self.calls, [])
        self.assertEqual(len(self.file.read_text(encoding='ascii').split()), 1)


if __name__ == '__main__':
    unittest.main()
