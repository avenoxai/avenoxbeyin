"""The advisor for one turn and for `context --jev`: opt-in, fail-open, what is sent and what is kept. Offline."""
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
import importlib.util
from unittest.mock import patch

from v3_package_helpers import ROOT, inherited_env, unhurried_advisor

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
import beyin_v3_passage as passage
from beyin_v3_sync import SyncEngine

QUERY = 'how do we deploy the quartz site'
DEFAULT_CAP = advisor.auto_context.__kwdefaults__['timeout_cap']
SECRET = 'sk-' + 'a' * 40


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(root / 'state', self.vault)
        self.state = self.store.state_dir
        self.calls = []
        self.answers = dict(topical=0.9)
        self.env = patch.dict(os.environ, {'TYPESAFE_API_KEY': 'synthetic-key'}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        unhurried_advisor(self, advisor)
        indexing = patch.object(passage, 'BUILD_SECONDS', 60)
        indexing.start()
        self.addCleanup(indexing.stop)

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


class AutoContextTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.answers.update(deploy=0.9, pricing=0.05, rollback=0.1, journal=0.99)
        self.record('pricing', 'Quartz pricing: deploy the yearly plan at ninety dollars.')
        self.record('deploy', 'Quartz deploy steps: push to main, the site server pulls.')
        # One shared word only: below the strict matcher's bar, inside the loose pool.
        self.record('rollback', 'Undo a release: revert the previous commit, then deploy again.')

    def scored(self):
        return [row for row in self.log() if row.get('event') == 'auto_context'][0]

    def test_nullable_titles_are_empty_bounded_and_do_not_mutate_records(self):
        self.config()
        for i, title in enumerate((None, '', 'Başlık ' * 40, 123)):
            with self.subTest(title=title):
                ident = 'nullable-' + str(i)
                text = 'Quartz deploy steps: push to main, the site server pulls.'
                (self.vault / (ident + '.md')).write_text(text, encoding='utf-8')
                self.store.ingest(dict(id=ident, title=title, text=text, source=ident + '.md'))
                self.calls.clear()
                self.filtered(transport=self.accept)
                self.assertIn(str(title or '')[:160], self.sent_titles())
                self.assertNotIn('None', self.sent_titles())
                indexed = {r['id']: r for r in self.store.candidates(QUERY)}
                self.assertEqual(indexed[ident]['title'], title)

    def test_missing_title_is_empty_in_auto_card(self):
        text = 'Quartz deploy the site with no explicit title.'
        (self.vault / 'missing.md').write_text(text, encoding='utf-8')
        self.store.ingest(dict(id='missing', text=text, source='missing.md'))
        self.config()
        self.filtered(transport=self.accept)
        self.assertEqual(self.sent_titles().count(''), 1)

    def test_on_adds_a_loose_match_only_above_the_rescue_bar(self):
        self.config()
        self.answers.update(pricing=0.9, rollback=client.THRESHOLDS[('typesafe', '*')]['rescue'] - 0.05)
        self.assertNotIn('rollback', self.ids(self.filtered()))
        self.answers.update(rollback=0.9)
        shutil.rmtree(self.state / '.cache')  # same request body, so the first answer is cached
        result = self.filtered()
        self.assertEqual(sorted(self.ids(result)), ['deploy', 'pricing', 'rollback'])
        self.assertEqual(result['jev'], dict(dropped=0, added=1))
        self.assertEqual(sorted(c['id'] for c in result['citations']), ['deploy', 'pricing', 'rollback'])

    def test_strict_match_survives_a_middling_score_a_loose_one_does_not(self):
        self.config()
        self.answers.update(pricing=0.45, rollback=0.45)
        self.assertEqual(sorted(self.ids(self.filtered())), ['deploy', 'pricing'])

    def test_question_with_no_strict_match_can_still_be_answered(self):
        self.config()
        self.answers.update(rollback=0.9)
        query = 'how to undo what went live'
        self.assertEqual(self.ids(self.local(query)), [])
        self.assertEqual(self.ids(self.filtered(query)), ['rollback'])

    def test_session_logs_and_private_notes_never_enter_the_pool(self):
        self.config()
        self.record('journal', 'Today we tried to deploy twice.', source='daily/2026-01-01.md')
        self.record('hidden', 'Private deploy credentials live elsewhere.', visibility='private')
        self.filtered()
        self.assertEqual(sorted(self.sent_titles()), ['deploy', 'pricing', 'rollback'])

    def test_a_drop_returns_its_room_to_the_kept_record_text(self):
        detail = ' '.join('Deploy step %d checks the quartz site build.' % i for i in range(20))
        self.record('price-long', 'Quartz pricing: deploy the yearly plan at ninety dollars. ' + detail)
        self.record('deploy-long', 'Quartz deploy steps: push to main, the site server pulls. ' + detail)
        self.answers.update({'price-long': 0.05, 'deploy-long': 0.9})
        self.config()
        local = self.store.context_for('claude', QUERY, strict=True, budget_chars=1500)
        clipped = {r['id']: r['text'] for r in local['records']}
        self.assertIn('price-long', clipped)
        self.assertTrue(next(r for r in local['records'] if r['id'] == 'deploy-long')['text_truncated'])
        result = self.filtered(context=local, budget_chars=1500)
        self.assertNotIn('price-long', self.ids(result))
        kept = next(r for r in result['records'] if r['id'] == 'deploy-long')
        # The first pack cut this text to share the budget; the drop frees room, so the final
        # pack starts again from the retrieved excerpt instead of the earlier clip.
        self.assertGreater(len(kept['text']), len(clipped['deploy-long']))
        self.assertLessEqual(result['used_chars'], 1500)
        # The final envelope is packed from the unclipped originals as well.
        self.assertEqual([s['id'] for s in result.sources], self.ids(result))
        self.assertGreaterEqual(len(next(s for s in result.sources if s['id'] == 'deploy-long')['text']),
                                len(kept['text']))

    def test_budget_bounds_the_final_set(self):
        self.config()
        self.answers.update(pricing=0.9, rollback=0.9)
        result = self.filtered(budget_chars=700)
        self.assertLess(len(result['records']), 3)
        self.assertLessEqual(result['used_chars'], 700)

    def test_no_config_mode_on_without_feature_and_off_never_call(self):
        self.assertEqual(self.filtered(), self.local())
        client.set_mode(self.state, 'on')
        self.assertEqual(self.filtered(), self.local())
        client.set_mode(self.state, 'off', enable=['auto_context'])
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

    def test_nothing_to_change_returns_the_local_result_itself(self):
        self.config()
        self.answers.update(pricing=0.95)
        self.assertEqual(self.filtered(), self.local())

    def test_on_orders_by_score(self):
        self.config()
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
        self.assertEqual(self.ids(self.filtered(context=local)), ['local'])
        self.assertNotIn('local', self.sent_titles())
        self.assertEqual(self.scored()['dropped'], len(local['records']) - 1)

    def test_shadow_calls_but_changes_nothing_and_logs_counters(self):
        self.config('shadow')
        self.assertEqual(sorted(self.ids(self.local())), ['deploy', 'pricing'])  # rollback shares one word only
        self.assertEqual(self.filtered(), self.local())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual({k: self.scored()[k] for k in ('strict', 'loose', 'dropped', 'rescued', 'gate_passed')},
                         dict(strict=2, loose=1, dropped=1, rescued=0, gate_passed=True))

    def test_log_holds_no_text_and_no_key(self):
        self.config()
        self.filtered()
        raw = (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8')
        for marker in ('quartz', 'Quartz', 'ninety', 'synthetic-key', 'deploy the'):
            self.assertNotIn(marker, raw)
        self.assertEqual(client.status(self.state)['last_24h']['calls'], 1)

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

    def test_kill_switch(self):
        self.config()
        (self.state / 'jev.disabled').write_text('', encoding='utf-8')
        self.assertEqual(self.filtered(), self.local())
        self.assertFalse(self.calls)

    def test_source_changed_during_call_recomputes_safe_local(self):
        self.config()
        local = self.local()
        def edits(url, body, key, timeout):
            (self.vault / 'deploy.md').write_text('changed', encoding='utf-8')
            return self.transport(url, body, key, timeout)
        result = self.filtered(transport=edits)
        self.assertNotIn('deploy', self.ids(result))
        self.assertEqual(result, self.store.context_for('claude', QUERY, strict=True, budget_chars=6000))
        self.assertEqual(result['stale_count'], 1)

    def test_excerpt_is_bounded(self):
        self.record('long', 'Quartz deploy site ' + 'x' * 5000)
        self.answers['long'] = 0.9
        self.config()
        self.filtered()
        self.assertTrue(all(len(n['excerpt']) <= advisor.AUTO_EXCERPT for n in self.calls[0][0]['state']['notes'].values()))

    def test_strict_precedence_in_auto_pool_evaluates_all_strict_candidates(self):
        strict = ['strict%d' % i for i in range(1, 6)]
        for ident in strict:
            self.record(ident, f'Quartz deploy site documentation part {ident[-1]}.')
        for i in range(1, 5):  # these share one word with the question
            self.record(f'loose{i}', f'Single word deploy step variation {i}.')
        self.config('shadow')
        self.filtered(transport=self.accept)
        self.assertLessEqual(set(strict), set(self.sent_titles()))
        # The strict matches come first; three loose ones fill the remaining places of the pool.
        self.assertEqual(len(self.sent_titles()), 8)
        self.assertEqual((self.scored()['strict'], self.scored()['loose']), (5, 3))

    def test_session_logs_do_not_use_up_the_loose_window(self):
        # #533: session logs that repeat the prompt's words took every place before they were filtered out.
        for day in range(2 * advisor.AUTO_POOL):
            self.record('log%d' % day, 'Went live, then undo. Undo again, live again.',
                        source='daily/2026-01-%02d.md' % (day + 1))
        self.answers.update(rollback=0.9)
        self.config()
        query = 'how to undo what went live'
        self.assertEqual(self.ids(self.local(query)), [])
        self.assertEqual(self.ids(self.filtered(query)), ['rollback'])
        self.assertEqual(self.sent_titles(), ['rollback'])
        # The same for a vault whose passage index is still pending: it ranks by words only.
        self.calls.clear()
        shutil.rmtree(self.state / '.cache')
        with patch.object(passage, 'loose_ranking', return_value=[], create=True):
            self.assertEqual(self.ids(self.filtered(query)), ['rollback'])
        self.assertEqual(self.sent_titles(), ['rollback'])

    def long_note_vault(self, **handbook):
        # A strict floor nobody reaches stands in for a paraphrased prompt: only loose matches remain.
        (self.state / 'retrieval.json').write_text(json.dumps({'strict_floor': 0.9}), encoding='utf-8')
        filler = 'Notes on layout, colours, fonts, spacing, images, menus and footers for the pages we publish. '
        sections = ['## Part %d\n\n%s' % (i, filler * 6) for i in range(10)]
        sections[6] = '## Part 6\n\n' + filler * 3 + 'The preview server listens on port 8080. ' + filler * 2
        self.record('handbook', '# Quartz handbook\n\n' + '\n\n'.join(sections), **handbook)
        for i in range(10):
            self.record('tip%d' % i, 'Quartz preview server tip %d: restart the quartz preview server.' % i)
            self.answers['tip%d' % i] = 0.05
        self.answers['handbook'] = 0.9
        return 'which port does the quartz preview server listen on'

    def test_a_long_note_answering_in_one_section_reaches_a_card(self):
        # #533: ten short notes that repeat the common words outrank the long note as a whole; its
        # matching section ranks first by passage.
        query = self.long_note_vault()
        words = [r['id'] for r in self.store.candidates(query, limit=16)]
        self.assertGreater(words.index('handbook'), advisor.AUTO_POOL)
        self.config()
        self.assertEqual(self.ids(self.local(query)), [])
        self.assertEqual(self.ids(self.filtered(query)), ['handbook'])
        sent = self.sent_titles()
        self.assertEqual(len(sent), advisor.AUTO_POOL)
        # The orders alternate: the first word match keeps its card.
        self.assertEqual(sent[:2], [words[0], 'handbook'])

    def test_the_passage_order_passes_the_same_gates(self):
        query = self.long_note_vault(remote_allowed=False)
        self.assertEqual(passage.loose_ranking(self.store, query)[:1], [])  # no strict pass yet
        self.config()
        self.filtered(query)
        self.assertEqual(passage.loose_ranking(self.store, query)[0], 'handbook')
        sent = self.sent_titles()
        self.assertNotIn('handbook', sent)
        self.assertEqual(len(sent), advisor.AUTO_POOL)
        # An index built for another project scope is not reused.
        self.assertEqual(passage.loose_ranking(self.store, query, project='other'), [])

    def test_the_passage_order_reads_hyphenated_names_like_the_strict_pass(self):
        # #430 with #533: the loose order ranks with the strict pass's query terms, so the
        # joined stem of a hyphenated name stands in for its part and is never a term of its own.
        self.record('plugin', 'The claude-mem plugin keeps session notes between runs.')
        query = 'where does claude-mem keep the session notes'
        with patch.object(passage, 'search', wraps=passage.search) as spy:
            self.local(query)
            self.assertTrue(passage.loose_ranking(self.store, query))
        (strict_args, strict_kw), (loose_args, loose_kw) = [(c.args, c.kwargs) for c in spy.call_args_list]
        self.assertTrue(strict_kw.get('compounds'))
        self.assertEqual(loose_kw.get('compounds'), strict_kw['compounds'])
        self.assertEqual(set(loose_args[1]), set(strict_args[1]))
        self.assertNotIn(runtime._stem('claudemem'), set(loose_args[1]))

    def test_a_pending_index_leaves_the_word_order_alone(self):
        query = self.long_note_vault()
        self.local(query)
        self.assertEqual(passage.loose_ranking(self.store, query)[0], 'handbook')
        # A later turn whose cold build runs out of time falls back to the note-level path;
        # the earlier pass's index must not rank its loose pool.
        with patch.object(passage, 'build', side_effect=passage.IndexPending('pending')):
            self.local(query)
        self.assertEqual(passage.loose_ranking(self.store, query), [])

    def test_strict_exclude_applied_to_loose_candidates(self):
        (self.state / 'retrieval.json').write_text(json.dumps({'strict_exclude': ['archive/']}), encoding='utf-8')
        self.record('archived_loose', 'Single word deploy archived note.', source='archive/archived_deploy.md')
        self.answers['archived_loose'] = 0.99
        self.config()
        self.assertNotIn('archived_loose', self.ids(self.filtered()))
        self.assertNotIn('archived_loose', self.sent_titles())

    def test_audit_logs_each_note_without_text_once_it_is_enabled(self):
        self.config()
        self.answers.update(rollback=0.9)
        self.filtered()
        path = advisor._audit_log_path(self.state)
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
        for text in (QUERY, 'Quartz deploy steps', 'Quartz pricing'):
            self.assertNotIn(text, line)


class AuditTest(StoreCase):
    def run_cli(self, *args):
        """The command's result and the text a person sees."""
        loaded = []
        for name in ('beyin_v3', 'beyin_entry'):
            spec = importlib.util.spec_from_file_location('audited_' + name, ROOT / 'scripts' / (name + '.py'))
            loaded.append(importlib.util.module_from_spec(spec))
            spec.loader.exec_module(loaded[-1])
        cli, entry = loaded
        with redirect_stdout(io.StringIO()):
            result, _ = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'jev-audit', *args],
                                 return_result=True)
        return result['audit'], entry.human_result(result, 'jev-audit')

    def test_the_command_reports_and_switches_the_audit(self):
        self.assertEqual(advisor.load_audit_config(self.state),
                         dict(enabled=False, include_scores=True, include_topical=True))
        audit, human = self.run_cli('status')
        self.assertIs(audit['enabled'], False)
        self.assertIn('Jev auto_context denetimi: kapalı', human)
        audit, _ = self.run_cli('on', '--no-include-scores', '--no-include-topical')
        self.assertEqual(audit, dict(audit, enabled=True, include_scores=False, include_topical=False))
        audit, human = self.run_cli('off')
        self.assertIs(audit['enabled'], False)
        self.assertIn('Jev auto_context denetimi devre dışı bırakıldı', human)

    def test_row_after_an_interrupted_line_stays_readable(self):
        log_path = advisor._audit_log_path(self.state)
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

    def test_new_logs_start_without_an_empty_line(self):
        advisor._write_audit_log(self.state, {'at': '1'})
        self.assertEqual(advisor._audit_log_path(self.state).read_bytes(), b'{"at": "1"}\n')
        client.log_event(self.state, dict(purpose='retrieval', mode='on'))
        raw = (self.state / 'jev-calls.jsonl').read_bytes()
        self.assertTrue(raw.startswith(b'{') and raw.endswith(b'}\n'))
        self.assertEqual(raw.count(b'\n'), 1)


class CardPassageTest(StoreCase):
    """A card shows the passage that matches the question, not the opening of the note (#507)."""
    LOOSE = 'Quartz deploy steps and pricing'  # the notes below share one word with it

    def excerpt(self, ident, text, query=LOOSE, found=()):
        self.answers[ident] = 0.85
        self.config()
        self.record(ident, text)
        context = self.store.context_for('claude', query, strict=True, budget_chars=4000)
        self.assertEqual(self.ids(context), list(found))
        self.filtered(query, context, budget_chars=4000)
        self.assertEqual(self.sent_titles(), [ident])
        [card] = self.calls[0][0]['state']['notes'].values()
        self.assertLessEqual(len(card['excerpt']), advisor.AUTO_EXCERPT)
        return card['excerpt'], context

    def test_a_matching_section_of_a_long_note(self):
        filler = 'Alakasiz ofis masasi ve sandalye alimlari.\n' * 45
        excerpt, _ = self.excerpt('rollback', f'# Ofis Notlari\n\n{filler}\n## Geri Alma ve Dagitim\n'
                                  'Undo a release: revert the previous commit, then deploy again.\n')
        self.assertIn('Geri Alma ve Dagitim', excerpt)
        self.assertIn('deploy again', excerpt)
        self.assertNotIn('ofis masasi ve sandalye', excerpt)

    def test_the_matching_window_of_a_long_paragraph(self):
        excerpt, _ = self.excerpt('long', '# General\n\n' + 'Ordinary unrelated filler. ' * 29 +
                                  'Rollback deploy again.\n')
        self.assertIn('deploy again', excerpt)

    def test_a_matching_subheading_under_a_long_heading(self):
        excerpt, _ = self.excerpt('nested', '# ' + 'General background ' * 13 + '\n\n' + 'Unrelated filler. ' * 45 +
                                  '\n\n## Rollback deploy\n\nRestore the previous release.\n')
        self.assertIn('deploy', excerpt)
        self.assertIn('Restore the previous release.', excerpt)

    def test_a_short_root_match(self):
        excerpt, _ = self.excerpt('height', '# General\n\n' + 'Unrelated furniture records. ' * 45 +
                                  '\n\n## Ölçüm\n\nBoy: 180 cm.\n', 'quartz boyum pricing')
        self.assertIn('180 cm', excerpt)

    def test_note_level_strict_card_without_evidence_keeps_heading_aware_block(self):
        # While the passage index builds, strict context comes from the note level and has no evidence ranges.
        self.store.STRICT_PASSAGES = False
        query = 'postgres wal replikasyonu zirkon nasil'
        excerpt, context = self.excerpt(
            'wal', '# Sistem\n\n' + 'Giris ve alakasiz aciklama satirlari burada. ' * 30 +
            '\n\n## Postgres WAL Ayarlari\n\nPostgres WAL replikasyonu zirkon kovasi ile tetiklenir.\n\n' +
            'Diger kayitlar burada durur. ' * 30 + '\n', query, found=['wal'])
        self.assertEqual(getattr(context, 'evidence', {}), {})
        self.assertEqual(excerpt, advisor.card_excerpt(context.sources[0], query))
        self.assertTrue(excerpt.startswith('Sistem > Postgres WAL Ayarlari\n\n'))
        self.assertNotIn('alakasiz', excerpt)

    def test_excerpt_short_roots_keep_whole_words_and_project_exclusions(self):
        for query, project, tail in [('durum', None, 'Dur: red traffic light.'),
                                     ('boyum', 'boy', 'Boy: 180 cm.')]:
            with self.subTest(query=query, project=project):
                text = '# General\n\n' + ('Unrelated furniture records. ' * 45)
                text += '\n\n## Detail\n\n' + tail
                self.assertEqual(advisor.card_excerpt({'text': text}, query, project),
                                 text[:advisor.AUTO_EXCERPT])

    def test_card_excerpt_preserves_short_note_and_strict_passage(self):
        # text_truncated: the record already carries a passage.
        for text, truncated in (('Kisa metin.', False), ('## Hedef Bolum\n\nPasaj metni.', True)):
            record = {'id': 'x', 'text': text, 'text_truncated': truncated}
            self.assertEqual(advisor.card_excerpt(record, 'farkli sorgu'), text)


class ManualPassageTest(StoreCase):
    """`context --jev` sends the passage that matches the question, not the note opening (#1205)."""

    def setUp(self):
        super().setUp()
        client.set_mode(self.state, 'on', enable=['context'])

    def sent(self):
        """The note texts in the cards, without the question that every request repeats."""
        return [json.loads(card['statement'])['text'] for body, _timeout in self.calls
                for card in body['state']['candidates']]

    def ask(self, text, query='Quartz rollback procedure', **extra):
        self.record('note', text, project='demo', **extra)
        return advisor.advise_context(self.store, query, project='demo', transport=self.transport)

    def manual(self, text, query, **kw):
        out = advisor.card_excerpt(dict(text=text), query, 'demo', advisor.MANUAL_EXCERPT, **kw)
        self.assertLessEqual(len(out), advisor.MANUAL_EXCERPT)
        return out

    def test_a_late_match_in_a_long_note_reaches_jev_within_budget(self):
        self.ask('# Log\n\n' + 'Unrelated office furniture inventory line.\n' * 60 +
                 '\n## Rollback\n\nQuartz rollback procedure: revert the commit.\n')
        self.assertIn('Quartz rollback procedure: revert the commit', '\n'.join(self.sent()))
        self.assertLessEqual(max(map(len, self.sent())), advisor.MANUAL_EXCERPT)

    def test_a_short_note_is_sent_unchanged(self):
        self.ask('Quartz rollback procedure: revert the commit.')
        self.assertEqual(self.sent(), ['Quartz rollback procedure: revert the commit.'])

    def test_excerpt_never_exceeds_manual_limit(self):
        text = '# Log\n\n' + 'Filler sentence. ' * 200 + '\n\nQuartz rollback procedure here.\n'
        self.assertIn('rollback procedure', self.manual(text, 'Quartz rollback procedure'))
        self.assertEqual(self.manual(text, ''), text[:advisor.MANUAL_EXCERPT])

    def test_excerpt_starts_at_the_matching_section_not_at_the_one_before_it(self):
        answer = 'It is 42.500 TL a month from January, paid to the owner on the fifth.'
        for size in (5, 15, 25):  # moves the matching heading inside the window of the section before it
            with self.subTest(size=size):
                text = ('# Minutes\n\n' + '## Marketing\n\n' + 'The poster is ready. ' * 60 + '\n\n## Garden\n\n' +
                        'The trees were cut. ' * size + '\n\n## Storage rent\n\n' + answer +
                        '\n\n## Other\n\n' + 'Nothing else was said. ' * 60)
                out = self.manual(text, 'storage rent', fill=True)
                self.assertTrue(out.startswith('Minutes > Storage rent\n\n' + answer), out[:80])
                self.assertEqual(len(out), advisor.MANUAL_EXCERPT)

    def test_excerpt_prefers_the_window_that_holds_the_words_of_neighbouring_blocks(self):
        # Each section holds one word of the question; only the last two hold both, side by side.
        text = ('# Minutes\n\n## Printer\n\n' + 'The storage of the printer is full. ' + 'The poster is ready. ' * 60 +
                '\n\n## Depot\n\nThe storage stays with us.\n\n## Money\n\nThe rent is 42.500 TL.\n')
        out = self.manual(text, 'storage rent', fill=True)
        self.assertTrue(out.startswith('Minutes > Depot'), out[:80])
        self.assertIn('The rent is 42.500 TL.', out)

    AGENDA = ('# Kurul\n\n## Gündem\n\nDepo kirası toplantının sonunda konuşulacak.\n\n## Bahçe\n\n' +
              'Ağaçlar budandı, çitler boyandı. ' * 30)

    def test_a_passing_mention_does_not_hide_the_sections_that_answer_together(self):
        # The agenda has two of the three words; "Depo" and "Para" hold all three side by side.
        result = self.ask(self.AGENDA + '\n\n## Depo\n\nDepo bizde kalıyor.\n\n## Para\n\n'
                          'Kirası Ocak ayından itibaren 42.500 TL oldu.\n\n## Diğer\n\n' +
                          'Yeni sandalyeler geldi. ' * 10,
                          'ocak depo kirası ne kadar')
        self.assertIn('42.500 TL', '\n'.join(self.sent()))
        self.assertEqual(self.ids(result), ['note'])

    def test_a_heading_that_names_the_question_wins_over_an_equal_passing_mention(self):
        out = self.manual(self.AGENDA + '\n\n## Depo kirası\n\nAylık 42.500 TL ödenecek.\n',
                          'depo kirası ne kadar', fill=True)
        self.assertTrue(out.startswith('Kurul > Depo kirası\n\nAylık 42.500 TL'), out[:80])

    def test_a_secret_in_the_matching_window_blocks_remote_send(self):
        secret = 'sk-' + 'A1b2C3d4' * 5
        result = self.ask('# Log\n\n' + 'Filler line.\n' * 120 + '\nQuartz rollback procedure token ' + secret + '\n')
        self.assertNotIn(secret, json.dumps(self.calls))
        self.assertNotIn(secret, json.dumps(result.get('jev', {})))

    def test_remote_disallowed_note_is_never_sent(self):
        self.ask('# Log\n\n' + 'Filler line.\n' * 120 + '\nQuartz rollback procedure private.\n', remote_allowed=False)
        self.assertNotIn('procedure private.', json.dumps(self.calls))


class HookWiringTest(unittest.TestCase):
    """The hook reaches the advisor only behind jev.json, and survives its failure."""

    def sync(self, notes):
        """A synced vault with these notes ({path: text})."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault, self.state = Path(tmp.name).resolve() / 'vault', Path(tmp.name).resolve() / 'state'
        for source, text in notes.items():
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()

    def run_hook(self, prompt, transport=None):
        """The context the hook adds to this prompt."""
        import beyin_v3_hook as hook
        payload = json.dumps(dict(hook_event_name='UserPromptSubmit', session_id='s', prompt=prompt))
        output = io.StringIO()
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude']
        env = inherited_env(BEYIN_V3_NO_SPAWN='1', TYPESAFE_API_KEY='synthetic-key')
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(payload)), \
                patch.dict(os.environ, env, clear=True), patch.object(hook, 'HOOK_BUDGET', 60), \
                patch.object(client, '_transport', transport or client._transport), redirect_stdout(output):
            hook.main()
        return json.loads(output.getvalue()).get('hookSpecificOutput', {}).get('additionalContext', '')

    def test_hook_filters_when_enabled_and_is_unchanged_otherwise(self):
        self.sync({'notes/deploy.md': '---\nid: deploy\n---\nQuartz deploy steps: push to main.\n',
                   'notes/pricing.md': '---\nid: pricing\n---\nQuartz pricing: deploy the yearly plan.\n'})
        self.assertIn('pricing', self.run_hook(QUERY))
        client.set_mode(self.state, 'on', enable=['auto_context'])

        def transport(url, body, key, timeout):
            low = [name for name, note in body['state']['notes'].items() if 'pricing' in note['excerpt']]
            return {'answers': {q: {'type': 'noul', 'noul': 0.05 if q in low else 0.9} for q in body['questions']}}
        text = self.run_hook(QUERY, transport)
        self.assertIn('deploy steps', text)
        self.assertNotIn('yearly plan', text)
        self.assertIn('"dropped": 1', text)
        with patch.object(advisor, 'auto_context', side_effect=RuntimeError('boom')):
            self.assertIn('yearly plan', self.run_hook(QUERY))

    def test_hook_keeps_strict_project_rule_below_jev_threshold(self):
        folder = 'projects/İstanbul Arşivi'
        self.sync({source: f'---\nid: {ident}\ntitle: {ident}\n{metadata}---\n{text}\n'
                   for source, ident, text, metadata in (
            (folder + '/Kurallar.md', 'rules', 'Quartz deploy rollback uses the amber switch.', ''),
            (folder + '/private.md', 'hidden', 'Quartz deploy rollback uses the private switch.',
             'visibility: private\n'),
            (folder + '/Şifre/hidden.md', 'sensitive', 'Quartz deploy rollback uses the sensitive switch.', ''),
            (folder + '/loose.md', 'loose', 'Confirm the rollback.', ''),
            ('notes/control.md', 'control', 'Quartz deploy rollback uses the silver switch.', ''))})
        (self.state / 'retrieval.json').write_text(json.dumps(
            {'strict_exclude': ['projects/'], 'strict_keep': [folder]}, ensure_ascii=False), encoding='utf-8')
        prompt = 'quartz deploy rollback switch'
        before = self.run_hook(prompt)
        self.assertIn('amber switch', before)
        self.assertIn('silver switch', before)
        client.set_mode(self.state, 'on', enable=['auto_context'])
        advisor.save_audit_config(self.state, {'enabled': True})
        sent = []

        def transport(url, body, key, timeout):
            sent.extend(note['title'] for note in body['state']['notes'].values())
            return {'answers': {q: {'type': 'noul', 'noul': 0.99 if q == 'topical' else 0.05}
                                for q in body['questions']}}
        text = self.run_hook(prompt, transport)
        self.assertCountEqual(sent, ['rules', 'control'])
        self.assertIn('amber switch', text)
        for absent in ('silver switch', 'private switch', 'sensitive switch', 'Confirm the rollback'):
            self.assertNotIn(absent, text)
        self.assertIn('"dropped": 1', text)
        audit = json.loads(advisor._audit_log_path(self.state).read_text(encoding='utf-8').splitlines()[-1])
        by_source = {note['source_id']: note for note in audit['notes']}
        self.assertLess(by_source['rules']['score'], by_source['rules']['threshold'])
        self.assertEqual((by_source['rules']['outcome'], by_source['control']['outcome']), ('kept', 'dropped'))

    def test_hook_continuation_keeps_the_delivered_tail_without_an_advisor_call(self):
        marker, filler = 'Quartz rollback uses the amber switch.', 'Unrelated background.'
        self.sync({'notes/guide.md': '---\nid: guide\n---\n# Overview\n\n' + (filler + ' ') * 120 +
                   '\n\n## Recovery\n\n' + marker})
        client.set_mode(self.state, 'on', enable=['auto_context'])
        first = self.run_hook('explain quartz rollback switch', lambda url, body, key, timeout: {
            'answers': {q: {'type': 'noul', 'noul': .99} for q in body['questions']}})
        self.assertIn(marker, first)
        with patch.object(advisor, 'auto_context', side_effect=AssertionError('continuation called advisor')) as remote:
            follow = self.run_hook('bunu detaylandır')
        remote.assert_not_called()
        self.assertIn(marker, follow)
        self.assertEqual(filler in first, filler in follow)


if __name__ == '__main__':
    unittest.main()
