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
import time
import unittest
from unittest.mock import patch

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
                                 timeout_cap=2.0, transport=self.transport)
        self.assertEqual(len(self.calls), 1)
        self.assertLessEqual(self.calls[0][1], 1.5)

    def test_no_full_index_eligibility_pass_on_the_hook_path(self):
        local = self.store.context_for('claude', QUERY, strict=True)
        real = self.store._retrieve
        passes = []

        def spy(query, *args, **kwargs):
            if kwargs.get('snapshot') and kwargs.get('limit') == 100000:
                passes.append(query)
            return real(query, *args, **kwargs)
        with patch.object(self.store, '_retrieve', side_effect=spy):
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


if __name__ == '__main__':
    unittest.main()
