import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from v3_line_endings_test import module
from v3_package_helpers import isolated_env, unhurried_advisor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client

QUERY = 'how did we deploy the quartz site'
DEFAULT_CAP = advisor.auto_context.__kwdefaults__['timeout_cap']
SECRET = 'sk-' + 'a' * 40

class StoreCase(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(root / 'state', self.vault)
        self.state = self.store.state_dir
        self.calls = []
        self.answers = dict(topical=0.9)
        self.enterContext(patch.dict(os.environ, {'TYPESAFE_API_KEY': 'synthetic-key'}, clear=True))
        unhurried_advisor(self, advisor)

    def record(self, ident, text, **extra):
        path = self.vault / extra.pop('source', ident + '.md')
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, title=ident, text=text, source=path.relative_to(self.vault).as_posix(), **extra))

    def config(self, mode='on', features=('auto_context',)):
        client.set_mode(self.state, mode, enable=features)

    def transport(self, url, body, key, timeout):
        self.calls.append((body, timeout))
        notes = body['state']['notes']
        answers = {'topical': {'type': 'noul', 'noul': self.answers['topical']}}
        for key_, note in notes.items():
            answers[key_] = {'type': 'noul', 'noul': self.answers[note['title']]}
        return {'answers': answers, 'usage': {'input_tokens': 321}}

    def local(self, query=QUERY):
        return self.store.context_for('claude', query, strict=True)

    def filtered(self, query=QUERY, context=None, transport=None, **kw):
        return advisor.auto_context(self.store, 'claude', query, self.local(query) if context is None else context,
                                    budget_chars=kw.pop('budget_chars', 6000), transport=transport or self.transport, **kw)

    def ids(self, context):
        return [r['id'] for r in context['records']]

    def log(self):
        path = self.state / 'jev-calls.jsonl'
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []

    def accept(self, url, body, key, timeout):
        self.calls.append((body, timeout))
        return {'answers': {q: {'type': 'noul', 'noul': 0.9} for q in body['questions']}}

    def sent_titles(self):
        return [n['title'] for body, _timeout in self.calls for n in body['state']['notes'].values()]

def restricted_notes(case):
    for marker, fields in [('LOCALONLY', dict(remote_allowed=False)), ('SENSITIVE', dict(sensitivity='sensitive')),
                           ('PRIVATE', dict(visibility='private')), ('DAILY', dict(source='daily/2026-01-01.md'))]:
        case.record(marker.lower(), 'Quartz deploy MARKER' + marker, **fields)
    return ('MARKERLOCALONLY', 'MARKERSENSITIVE', 'MARKERPRIVATE', 'MARKERDAILY')

class DeploymentCase(StoreCase):
    project = None

    def setUp(self):
        super().setUp()
        self.answers.update(deploy=0.9, pricing=0.05, rollback=0.1, journal=0.99)
        self.record('pricing', 'Quartz site pricing: deploy the yearly plan at ninety dollars.', project=self.project)
        self.deploy = self.record('deploy', 'Quartz deploy steps: push to main, the site server pulls.', project=self.project)
        self.record('rollback', 'Undo a release: revert the previous commit, then deploy again.', project=self.project)

class AutoContextTest(DeploymentCase):
    def test_missing_and_nullable_titles_are_bounded_without_changing_notes(self):
        self.config()
        text = 'Quartz deploy steps: push to main, the site server pulls.'
        expected = ['pricing', 'deploy', 'rollback']
        fields = [{}, *(dict(title=t) for t in (None, '', 'Başlık ' * 40, 123))]
        for i, item in enumerate(fields):
            source = f'note{i}.md'
            (self.vault / source).write_text(text, encoding='utf-8')
            self.store.ingest(dict(id=f'note{i}', text=text, source=source, **item))
            expected.append(str(item.get('title') or '')[:160])
        self.filtered(transport=self.accept)
        self.assertCountEqual(self.sent_titles(), expected)
        indexed = {r['id']: r for r in self.store.candidates(QUERY)}
        for i, item in enumerate(fields):
            self.assertEqual(indexed[f'note{i}'].get('title'), item.get('title'))

    def test_on_adds_a_loose_match_only_above_the_rescue_bar(self):
        self.config()
        self.assertCountEqual(self.ids(self.local()), ['deploy', 'pricing'])
        self.answers.update(pricing=0.9, rollback=client.THRESHOLDS[('typesafe', '*')]['rescue'] - 0.05)
        self.assertNotIn('rollback', self.ids(self.filtered()))
        self.answers.update(rollback=0.9)
        shutil.rmtree(self.state / '.cache')  # same request body, so the first answer is cached
        result = self.filtered()
        self.assertCountEqual(self.ids(result), ['deploy', 'pricing', 'rollback'])
        self.assertEqual(result['jev'], dict(dropped=0, added=1))
        self.assertEqual(sorted(c['id'] for c in result['citations']), ['deploy', 'pricing', 'rollback'])
        result = self.filtered(budget_chars=700)
        self.assertLess(len(result['records']), 3)
        self.assertLessEqual(result['used_chars'], 700)

    def test_private_daily_and_excluded_folders_never_enter_the_pool(self):
        (self.state / 'retrieval.json').write_text(json.dumps({'strict_exclude': ['archive/']}), encoding='utf-8')
        for name, meta in [('archived', dict(source='archive/file.md')), ('journal', dict(source='daily/2026-01-01.md')),
                           ('hidden', dict(visibility='private'))]:
            self.record(name, 'Today we tried to deploy twice.', **meta)
        self.config()
        self.filtered(transport=self.accept)
        self.assertCountEqual(self.sent_titles(), ['deploy', 'pricing', 'rollback'])

    def test_a_later_day_is_never_sent_and_does_not_stay_alone(self):
        self.config()
        self.record('day', 'Quartz deploy steps: the site server no longer pulls.', source='daily/2026-01-01.md')
        for name in ('deploy', 'pricing'):
            os.utime(self.vault / (name + '.md'), (1.7e9, 1.7e9))
        self.assertEqual(self.ids(self.local())[-1], 'day')
        for scores, expected in ((dict(deploy=0.9, pricing=0.05), ['day', 'deploy']), (dict(deploy=0.05, pricing=0.05), [])):
            self.answers.update(scores)
            shutil.rmtree(self.state / '.cache', ignore_errors=True)
            self.assertEqual(sorted(self.ids(self.filtered())), expected)
            self.assertNotIn('no longer pulls', json.dumps([call[0] for call in self.calls]))

    def test_a_day_that_the_question_names_stays_alone_and_is_not_sent(self):
        self.config()
        self.record('day', 'Quartz site deploy steps: the server no longer pulls.', source='daily/2026-01-01.md')
        query = QUERY + ' on 2026-01-01'
        self.assertIn('day', self.ids(self.local(query)))
        self.answers.update(deploy=0.05, pricing=0.05, rollback=0.05)
        self.assertEqual(self.ids(self.filtered(query)), ['day'])
        self.assertTrue(self.calls)
        self.assertNotIn('no longer pulls', json.dumps([call[0] for call in self.calls]))

    def test_an_interrupted_update_still_keeps_excluded_folders_from_the_judge(self):
        self.config()
        (self.state / 'retrieval.json').write_text(json.dumps({'strict_exclude': ['archive/']}), encoding='utf-8')
        self.record('old', 'Quartz site deploy steps: the retired lever.', source='archive/old.md')
        import beyin_v3_passage
        older = {name: value for name, value in vars(beyin_v3_passage).items() if name not in ('asked_days', 'of_asked_day')}
        context = self.local(QUERY)
        with patch.dict(sys.modules, beyin_v3_passage=types.SimpleNamespace(**older)):
            self.filtered(QUERY, context)
        self.assertTrue(self.calls)
        self.assertNotIn('retired lever', json.dumps([call[0] for call in self.calls]))

    def test_a_drop_returns_its_room_to_the_kept_record_text(self):
        detail = ' '.join('Deploy step %d checks the quartz site build.' % i for i in range(20))
        self.record('price-long', 'Quartz site pricing: deploy the yearly plan at ninety dollars. ' + detail)
        self.record('steps-long', 'Quartz deploy steps: push to main, the site server pulls. ' + detail)
        self.answers.update({'price-long': 0.05, 'steps-long': 0.9})
        self.config()
        local = self.store.context_for('claude', QUERY, strict=True, budget_chars=2000)
        clipped = {r['id']: r['text'] for r in local['records']}
        self.assertIn('price-long', clipped)
        self.assertTrue(next(r for r in local['records'] if r['id'] == 'steps-long')['text_truncated'])
        result = self.filtered(context=local, budget_chars=2000)
        self.assertNotIn('price-long', self.ids(result))
        kept = next(r for r in result['records'] if r['id'] == 'steps-long')
        self.assertGreater(len(kept['text']), len(clipped['steps-long']))
        self.assertLessEqual(result['used_chars'], 2000)
        self.assertEqual([s['id'] for s in result.sources], self.ids(result))

    def test_no_config_mode_on_without_feature_and_off_never_call(self):
        self.assertEqual(self.filtered(), self.local())
        for mode, features in [('on', []), ('off', ['auto_context'])]:
            self.config(mode, features)
            self.assertEqual(self.filtered(), self.local())
        self.assertFalse(self.calls)
        self.assertFalse(self.log())

    def test_on_drops_off_topic_note_and_keeps_citations_in_step(self):
        self.config()
        result = self.filtered(timeout_cap=DEFAULT_CAP)
        self.assertEqual(self.ids(result), ['deploy'])
        self.assertEqual([c['id'] for c in result['citations']], ['deploy'])
        self.assertEqual(result['jev'], dict(dropped=1, added=0))
        self.assertFalse(result['abstained'])
        body, timeout = self.calls[0]
        self.assertLessEqual(timeout, 2.0)
        self.assertEqual(body['state']['request'], QUERY)
        # Keyed state plus backticked paths; list indexes bled between candidates in live measurement.
        for key in body['state']['notes']:
            self.assertIn('`notes.' + key + '`', body['questions'][key]['instructions'])
        raw = (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8')
        for marker in ('quartz', 'Quartz', 'ninety', 'synthetic-key', 'deploy the'):
            self.assertNotIn(marker, raw)
        self.assertEqual(client.status(self.state)['last_24h']['calls'], 1)

    def test_scores_keep_strict_matches_at_midpoint_and_order_rescues(self):
        self.config()
        self.answers.update(pricing=0.45, rollback=0.45)
        self.assertEqual(self.filtered(), self.local())
        shutil.rmtree(self.state / '.cache')
        self.answers.update(pricing=0.95, deploy=0.6, rollback=0.7)
        self.assertEqual(self.ids(self.filtered()), ['pricing', 'rollback', 'deploy'])

    def test_gate_failure_drops_everything(self):
        self.config()
        self.answers.update(topical=0.1, deploy=0.9, pricing=0.9)
        result = self.filtered()
        self.assertEqual(result['records'], [])
        self.assertTrue(result['abstained'])

    def test_gate_failure_cannot_drop_a_local_only_strict_record_it_never_scored(self):
        self.config()
        self.record('local', 'Quartz deploy site local policy.', remote_allowed=False)
        self.answers.update(topical=0.1)
        local = self.local()
        self.assertIn('local', self.ids(local))
        result = self.filtered(context=local)
        self.assertEqual(self.ids(result), ['local'])
        self.assertNotIn('local', self.sent_titles())
        scored = [row for row in self.log() if row.get('event') == 'auto_context']
        self.assertEqual(scored[0]['dropped'], len(local['records']) - 1)

    def test_shadow_calls_but_changes_nothing_and_logs_counters(self):
        self.config('shadow')
        self.assertEqual(self.filtered(), self.local())
        self.assertEqual(len(self.calls), 1)
        scored = [row for row in self.log() if row.get('event') == 'auto_context']
        self.assertEqual({k: scored[0][k] for k in ('strict', 'loose', 'dropped', 'rescued', 'gate_passed')},
                         dict(strict=2, loose=1, dropped=1, rescued=0, gate_passed=True))

    def test_failures_keep_local_context(self):
        self.config()
        local = self.local()
        def broken(url, body, key, timeout): raise OSError('down')
        self.assertEqual(self.filtered(transport=broken), local)
        def malformed(url, body, key, timeout): return {'answers': {'topical': {'type': 'noul', 'noul': 7}}}
        self.assertEqual(self.filtered(transport=malformed), local)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.filtered(), local)

    def test_short_prompt_secret_and_private_never_leave(self):
        self.config()
        self.assertEqual(self.filtered('deploy'), self.local('deploy'))
        leaking = QUERY + ' ' + SECRET
        self.assertEqual(self.filtered(leaking), self.local(leaking))
        context = self.local()
        context['records'][0]['visibility'] = 'private'
        self.assertEqual(self.filtered(context=context), context)
        self.assertFalse(self.calls)
        self.assertEqual([row['outcome'] for row in self.log()], ['skipped_sensitive'])
        (self.state / 'jev.disabled').write_text('', encoding='utf-8')
        self.assertEqual(self.filtered(), self.local())
        self.assertFalse(self.calls)

    def test_source_changed_during_call_recomputes_safe_local(self):
        self.config()
        def edits(url, body, key, timeout):
            (self.vault / 'deploy.md').write_text('changed', encoding='utf-8')
            return self.transport(url, body, key, timeout)
        result = self.filtered(transport=edits)
        self.assertNotIn('deploy', self.ids(result))
        self.assertEqual(result, self.store.context_for('claude', QUERY, strict=True, budget_chars=6000))
        self.assertEqual(result['stale_count'], 1)

    def test_strict_precedence_in_auto_pool_evaluates_all_strict_candidates(self):
        for i in range(5):
            self.record(f'strict{i}', f'Quartz deploy site documentation part {i}.')
            self.record(f'loose{i}', f'Single word deploy step variation {i}.')
        self.config('shadow')
        self.filtered(transport=self.accept)
        local = self.ids(self.local())
        self.assertTrue(local)
        self.assertLessEqual(set(local), set(self.sent_titles()))
        self.assertEqual(len(self.sent_titles()), advisor.AUTO_POOL)
        scored = [row for row in self.log() if row.get('event') == 'auto_context']
        self.assertEqual((scored[0]['strict'], scored[0]['loose']), (len(local), advisor.AUTO_POOL - len(local)))

    def test_session_logs_do_not_use_up_the_loose_window(self):
        # #533: filter daily notes before taking the first 2 * AUTO_POOL hits.
        for day in range(2 * advisor.AUTO_POOL):
            self.record('log%d' % day, 'Went live, then undo. Undo again, live again.',
                        source='daily/2026-01-%02d.md' % (day + 1))
        self.answers.update(rollback=0.9)
        self.config()
        query = 'how to undo what went live'
        self.assertEqual(self.ids(self.local(query)), [])
        self.assertEqual(self.ids(self.filtered(query)), ['rollback'])
        self.assertEqual(self.sent_titles(), ['rollback'])

    def long_note_vault(self):
        # #533: ten short notes repeat the prompt but only the handbook answers it.
        (self.state / 'retrieval.json').write_text(json.dumps({'strict_floor': 0.9}), encoding='utf-8')
        filler = 'Notes on layout, colours, fonts, spacing, images, menus and footers for the pages we publish. '
        sections = ['## Part %d\n\n%s' % (i, filler * 6) for i in range(10)]
        sections[6] = '## Part 6\n\n' + filler * 3 + 'The preview server listens on port 8080. ' + filler * 2
        self.record('handbook', '# Quartz handbook\n\n' + '\n\n'.join(sections))
        for i in range(10):
            self.record('tip%d' % i, 'Quartz preview server tip %d: restart the quartz preview server.' % i)
            self.answers['tip%d' % i] = 0.05
        self.answers['handbook'] = 0.9
        return 'which port does the quartz preview server listen on'

    def test_a_long_note_answering_in_one_section_reaches_a_card(self):
        query = self.long_note_vault()
        self.config()
        self.assertEqual(self.ids(self.local(query)), [])
        self.assertEqual(self.ids(self.filtered(query)), ['handbook'])
        sent = self.sent_titles()
        self.assertEqual(len(sent), advisor.AUTO_POOL)
        self.assertIn('handbook', sent)
        for note in self.calls[0][0]['state']['notes'].values():
            self.assertLessEqual(len(note['excerpt']), advisor.AUTO_EXCERPT)


    def test_full_pool_stops_screening_but_rechecks_sent_notes(self):
        query = self.long_note_vault()
        self.config('shadow')
        gate = advisor.advisor_gate(self.store)
        checked = []

        def screen(record):
            checked.append(record['title'])
            return gate(record)

        with patch.object(advisor, 'advisor_gate', return_value=screen):
            self.filtered(query)
        sent = self.sent_titles()
        self.assertEqual(len(sent), advisor.AUTO_POOL)
        self.assertEqual(set(checked), set(sent))
        self.assertTrue(all(checked.count(title) > 1 for title in sent))

def run_hook(vault, state, prompt):
    import beyin_v3_hook as hook
    payload = json.dumps(dict(hook_event_name='UserPromptSubmit', session_id='s', prompt=prompt))
    output = io.StringIO()
    argv = ['hook', '--vault', str(vault), '--state', str(state), '--harness', 'claude']
    with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(payload)), \
            patch.dict(os.environ, dict(isolated_env(Path(state).parent / 'ev'), TYPESAFE_API_KEY='synthetic-key'), clear=True), \
            patch.object(hook, 'HOOK_BUDGET', 60), redirect_stdout(output):
        hook.main()
    return json.loads(output.getvalue())

class HookWiringTest(StoreCase):
    def sync(self, notes):
        from beyin_v3_sync import SyncEngine
        for ident, source, text in notes:
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            visibility = 'visibility: private\n' if ident == 'hidden' else ''
            path.write_text(f'---\nid: {ident}\ntitle: {ident}\n{visibility}---\n{text}\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()

    def hook(self, prompt=QUERY):
        with patch.object(client, '_transport', self.transport):
            return run_hook(self.vault, self.state, prompt)['hookSpecificOutput']['additionalContext']

    def test_hook_filters_when_enabled_and_is_unchanged_otherwise(self):
        self.sync([('deploy', 'notes/deploy.md', 'Quartz site deploy steps: push to main.'),
                   ('pricing', 'notes/pricing.md', 'Quartz site pricing: deploy the yearly plan.')])
        self.assertIn('yearly plan', self.hook())
        self.config()
        self.answers.update(deploy=0.9, pricing=0.05)
        text = self.hook()
        self.assertIn('deploy steps', text)
        self.assertNotIn('yearly plan', text)
        self.assertIn('"dropped": 1', text)
        with patch.object(advisor, 'auto_context', side_effect=RuntimeError('boom')):
            self.assertIn('yearly plan', self.hook())

    def test_hook_keeps_strict_project_rule_below_jev_threshold(self):
        folder = 'projects/İstanbul Arşivi'
        self.sync([('rules', folder + '/Kurallar.md', 'Quartz deploy rollback uses the amber switch.'),
                   ('hidden', folder + '/private.md', 'Quartz deploy rollback uses the private switch.'),
                   ('sensitive', folder + '/Şifre/hidden.md', 'Quartz deploy rollback uses the sensitive switch.'),
                   ('loose', folder + '/loose.md', 'Confirm the rollback.'),
                   ('control', 'notes/control.md', 'Quartz deploy rollback uses the silver switch.')])
        policy = dict(strict_exclude=['projects/'], strict_keep=[folder])
        (self.state / 'retrieval.json').write_text(json.dumps(policy, ensure_ascii=False), encoding='utf-8')
        prompt = 'quartz deploy rollback switch'
        before = self.hook(prompt)
        self.assertIn('amber switch', before)
        self.assertIn('silver switch', before)
        self.config()
        advisor.save_audit_config(self.state, {'enabled': True})
        self.answers.update(rules=0.05, control=0.05)
        text = self.hook(prompt)
        self.assertCountEqual(self.sent_titles(), ['rules', 'control'])
        self.assertIn('amber switch', text)
        for excluded in ('silver switch', 'private switch', 'sensitive switch', 'Confirm the rollback'):
            self.assertNotIn(excluded, text)
        self.assertIn('"dropped": 1', text)
        audit = json.loads((self.state / advisor.AUTO_CONTEXT_AUDIT_LOG).read_text(encoding='utf-8').splitlines()[-1])
        notes = {n['source_id']: n for n in audit['notes']}
        self.assertLess(notes['rules']['score'], notes['rules']['threshold'])
        self.assertEqual((notes['rules']['outcome'], notes['control']['outcome']), ('kept', 'dropped'))

    def test_hook_continuation_keeps_the_delivered_tail_without_an_advisor_call(self):
        marker = 'Quartz rollback uses the amber switch.'
        text = '# Overview\n\n' + 'Unrelated background. ' * 120 + '\n\n## Recovery\n\n' + marker
        self.sync([('guide', 'notes/guide.md', text)])
        self.config()
        self.answers.update(guide=0.99)
        first = self.hook('explain quartz rollback switch')
        with patch.object(advisor, 'auto_context') as remote:
            follow = self.hook('bunu detaylandır')
        remote.assert_not_called()
        self.assertIn(marker, first)
        self.assertIn(marker, follow)
        self.assertEqual('Unrelated background.' in first, 'Unrelated background.' in follow)

class SyncedRecheckTest(StoreCase):
    """The check after the answer reads only the selected notes when sync certified the index."""
    NOTES = dict(deploy='Quartz deploy steps: push to main, the site server pulls.',
                 pricing='Quartz site pricing: deploy the yearly plan at ninety dollars.')

    def setUp(self):
        super().setUp()
        self.answers.update(deploy=0.9, pricing=0.05, newer=0.05)
        self.config()

    def note(self, ident, text, **fields):
        fields = dict(dict(id=ident, title=ident, project='alpha'), **fields)
        head = ''.join(f'{k}: {v}\n' for k, v in fields.items())
        (self.vault / (ident + '.md')).write_text(f'---\n{head}---\n{text}\n', encoding='utf-8')

    def sync(self):
        from beyin_v3_sync import SyncEngine
        self.assertEqual(SyncEngine(self.vault, self.state).sync()['status'], 'succeeded')

    def seed(self):
        for ident, text in self.NOTES.items():
            self.note(ident, text)
        self.sync()

    def run_auto(self, change=lambda: None):
        """The delivered context and how many full index reads came before and after the answer."""
        reads, answered = [], []
        full = self.store._records

        def counted():
            reads.append(bool(answered))
            return full()

        def answer(*args):
            change()
            answered.append(True)
            return self.transport(*args)

        context = self.store.context_for('claude', QUERY, project='alpha', strict=True, budget_chars=6000)
        self.assertIn('deploy', self.ids(context))
        with patch.object(self.store, '_records', counted):
            result = advisor.auto_context(self.store, 'claude', QUERY, context, project='alpha',
                                          budget_chars=6000, transport=answer)
        self.assertTrue(answered)
        return result, (reads.count(False), reads.count(True))

    def test_no_full_read_before_or_after_the_answer(self):
        self.seed()
        result, reads = self.run_auto()
        self.assertEqual(self.ids(result), ['deploy'])
        self.assertEqual(reads, (0, 0))
        for ids in (set(), {'deploy', 'pricing', 'gone'}):
            self.assertEqual(advisor._eligible(self.store, 'alpha', ids),
                             advisor._eligible(self.store, 'alpha', ids, self.store._records()))

    def test_a_supersedes_edge_keeps_the_full_read_and_the_same_result(self):
        self.note('old', 'Retired wording.')
        self.note('newer', 'Unrelated replacement.', supersedes='["old"]')
        self.seed()
        result, reads = self.run_auto()
        self.assertEqual(self.ids(result), ['deploy'])
        self.assertEqual(reads, (1, 1))

    def rewrite_row(self, **fields):
        with self.store._connect() as db:
            payload, = db.execute("SELECT payload FROM records WHERE id='deploy'").fetchone()
            db.execute("UPDATE records SET payload=? WHERE id='deploy'", (json.dumps(dict(json.loads(payload), **fields)),))

    def delete_row(self):
        with self.store._connect() as db:
            db.execute("DELETE FROM records WHERE id='deploy'")

    def supersede(self):
        self.record('newer', 'Unrelated replacement.', project='alpha', supersedes=['deploy'])

    def test_a_note_withdrawn_in_the_index_during_the_call_is_not_delivered(self):
        # The file stays as it was, so only the second read of the index can tell.
        for name, change in [('private', lambda: self.rewrite_row(visibility='private')),
                             ('moved', lambda: self.rewrite_row(project='beta')),
                             ('deleted', self.delete_row), ('superseded', self.supersede)]:
            with self.subTest(name):
                self.setUp()
                self.seed()
                result, _reads = self.run_auto(change)
                self.assertNotIn('deploy', self.ids(result))

    def test_the_selected_rows_alone_withdraw_a_note_that_a_sync_changed(self):
        def rewrite(**fields):
            self.note('deploy', self.NOTES['deploy'], **fields)
            self.sync()

        def delete():
            (self.vault / 'deploy.md').unlink()
            self.sync()

        for name, change in [('private', lambda: rewrite(visibility='private')),
                             ('moved', lambda: rewrite(project='beta')), ('deleted', delete)]:
            with self.subTest(name):
                self.setUp()
                self.seed()
                # The file check would catch these too; hold it open so the index read decides.
                with patch.object(advisor, '_fresh', return_value=True):
                    result, reads = self.run_auto(change)
                self.assertNotIn('deploy', self.ids(result))
                self.assertEqual(reads, (0, 0))

class AuditLogTest(DeploymentCase):
    def test_audit_logs_each_note_without_text_once_it_is_enabled(self):
        self.config()
        self.answers.update(rollback=0.9)
        self.filtered()
        path = self.state / advisor.AUTO_CONTEXT_AUDIT_LOG
        self.assertFalse(path.exists())
        advisor.save_audit_config(self.state, {'enabled': True})
        shutil.rmtree(self.state / '.cache')
        self.filtered()
        [line] = path.read_text(encoding='utf-8').splitlines()
        row = json.loads(line)
        self.assertLessEqual({'at', 'query_hash'}, set(row))
        self.assertEqual((row['mode'], row['gate_passed'], row['topical_score']), ('on', True, 0.9))
        self.assertEqual({n['source_id']: (n['outcome'], n['kept'], n['score']) for n in row['notes']},
                         {'deploy': ('kept', True, 0.9), 'pricing': ('dropped', False, 0.05),
                          'rollback': ('rescued', True, 0.9)})
        for text in (QUERY, 'Quartz deploy steps', 'Quartz site pricing'):
            self.assertNotIn(text, line)

class AuditTest(StoreCase):
    def run_cli(self, *args):
        cli = module(ROOT / 'scripts/beyin_v3.py', 'audit_cli')
        entry = module(ROOT / 'scripts/beyin_entry.py', 'audit_entry')
        with redirect_stdout(io.StringIO()):
            result, _ = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'jev-audit', *args],
                                 return_result=True)
        return result['audit'], entry.human_result(result, 'jev-audit')

    def test_the_command_reports_and_switches_the_audit(self):
        audit, human = self.run_cli('status')
        self.assertEqual(audit, dict(audit, enabled=False, include_scores=True, include_topical=True))
        self.assertIn('kapalı', human)
        audit, _ = self.run_cli('on', '--no-include-scores', '--no-include-topical')
        self.assertEqual(audit, dict(audit, enabled=True, include_scores=False, include_topical=False))
        audit, human = self.run_cli('off')
        self.assertIs(audit['enabled'], False)
        self.assertIn('devre dışı', human)

    def test_row_after_an_interrupted_line_stays_readable(self):
        log_path = self.state / advisor.AUTO_CONTEXT_AUDIT_LOG
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_bytes(b'{"at": "2026-01-01", "no')
        advisor._write_audit_log(self.state, {'at': 'ş1'})
        advisor._write_audit_log(self.state, {'at': 'ş2'})
        self.assertEqual(log_path.read_bytes(),
                         '{"at": "2026-01-01", "no\n{"at": "ş1"}\n{"at": "ş2"}\n'.encode('utf-8'))

        calls = self.state / 'jev-calls.jsonl'
        calls.write_bytes(b'{"purpose": "retrieval", "at"')
        for _ in range(2):
            client.log_event(self.state, dict(purpose='retrieval', mode='on', latency_ms=5, network_requests=1))
        self.assertEqual(client._recent(self.state)['calls'], 2)
        self.assertEqual(calls.read_bytes().count(b'\n'), 3)

if __name__ == '__main__':
    unittest.main()
