#!/usr/bin/env python3
"""#201, #206, #604. Which notes a `supersedes` value retires, what is reported instead, and the reads that leave retired notes out."""
import json
from pathlib import Path
import sys
import unittest

from v3_in_process import beyin_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, patient_hook, run_python, snapshot
from v3_passage_test import Vault, runtime

sys.path.append(str(ROOT / 'scripts'))
import beyin_entry as entry

QUERY = 'kalibrasyon kovası yedekleme kuralı'
NOTE_QUERY = 'synthetic calibration amber'
KEPT = ('active', 'aktif', 'current', 'verified', 'waiting later', 'Draft-review', '~~eski~~ aktif')
RETIRED = ('superseded', 'archived', 'ARŞİV', 'Eski', 'Superseded, see v3', '🗄️ arşiv')
AMBIGUOUS = 'ambiguous supersedes reference'
UNRESOLVED = 'unresolved supersedes reference'
CYCLE = 'supersedes reference is part of a cycle'
NOTICE = 'referans şu anda hiçbir notu emekli etmiyor'


class StatusGateTest(Vault):
    def setUp(self):
        super().setUp()
        for index, status in enumerate(KEPT + RETIRED):
            self.ingest(f'k{index}', f'Kalibrasyon kovası yedekleme kuralı sürüm {index}.',
                        f'notes/k{index}.md', status=status)
        self.ingest('plain', 'Kalibrasyon kovası yedekleme kuralı durumsuz.', 'notes/plain.md')

    def test_default_gate_drops_only_retired_statuses_on_every_route(self):
        kept = {f'k{index}' for index in range(len(KEPT))} | {'plain'}
        self.assertEqual({record['id'] for record in self.store.retrieve(QUERY, limit=20)['records']}, kept)
        automatic = {record['id'] for record in self.strict(QUERY)['records']}
        self.assertTrue(automatic and automatic <= kept)

    def test_explicit_statuses_still_reach_retired_notes(self):
        found = self.store.retrieve(QUERY, statuses=('archived', 'arşiv'), limit=20)['records']
        ids = {record['id'] for record in found}
        self.assertEqual(ids, {f'k{len(KEPT) + index}' for index in (1, 2, 5)})


class SupersedesReportTest(Vault):
    def resolved(self):
        return runtime.resolve_supersedes(self.store._records())

    def test_composed_path_retires_decomposed_source_not_another_projects_note(self):
        self.ingest('old', QUERY, 'north/O\u0308lçüm.md')
        self.ingest('other', QUERY, 'south/Ölçüm.md')
        self.ingest('new', 'Yeni karar.', 'north/new.md', supersedes=['[[north/Ölçüm.md#Plan]]'])
        self.assertEqual([r['id'] for r in self.store.retrieve(QUERY)['records']], ['other'])
        self.assertEqual(self.sources(QUERY), ['south/Ölçüm.md'])

    def test_missing_qualified_path_never_retires_a_namesake_in_another_folder(self):
        self.ingest('other', QUERY, 'south/O\u0308lçüm.md')
        references = ['[[north/Ölçüm.md#Plan]]', r'north\Ölçüm.md', 'north/O\u0308lçüm']
        self.ingest('new', 'Yeni karar.', 'north/new.md', supersedes=references)
        retired, dead = self.resolved()
        self.assertEqual(retired, set())
        self.assertEqual([(item['value'], item['reason']) for item in dead],
                         [(ref, UNRESOLVED) for ref in references])
        self.assertEqual(self.sources(QUERY), ['south/O\u0308lçüm.md'])

    def test_trailing_folders_resolve_like_lint_but_never_by_name_alone(self):
        self.ingest('old', QUERY, 'knowledge/kavramlar/Ölçüm.md')
        self.ingest('other', QUERY, 'south/Ölçüm.md')
        self.ingest('new', 'Yeni karar.', 'north/new.md', supersedes=['[[kavramlar/Ölçüm#Plan]]'])
        retired, dead = self.resolved()
        self.assertEqual((retired, dead), ({'old'}, []))
        self.assertEqual(self.sources(QUERY), ['south/Ölçüm.md'])
        self.ingest('twin', QUERY, 'arsiv/kavramlar/Ölçüm.md')
        retired, dead = self.resolved()
        self.assertEqual(retired, set())
        self.assertEqual([item['reason'] for item in dead], [AMBIGUOUS])

    def test_missing_supersedes_path_does_not_excuse_a_citation_of_a_rejected_namesake(self):
        rejected = {'id': 'old', 'source': 'south/O\u0308lçüm.md', 'kind': 'inference', 'validity': 'rejected'}
        note = {'id': 'new', 'source': 'north/new.md', 'text': '[[south/Ölçüm]]',
                'supersedes': ['north/Ölçüm.md']}
        dependents, _ = runtime.rejected_dependents([rejected, note])
        self.assertEqual([item['rejected_id'] for item in dependents], ['old'])
        note['supersedes'] = ['south/Ölçüm.md']
        self.assertEqual(runtime.rejected_dependents([rejected, note]), ([], []))

    def test_explicit_markdown_paths_never_match_a_rejected_suffix(self):
        rejected = {'id': 'r', 'source': 'other/notlar/Ölçüm.md', 'kind': 'inference', 'validity': 'rejected'}
        note = {'id': 'n', 'source': 'notlar/plan.md'}
        for target in ('./Ölçüm.md', '../notlar/Ölçüm.md', '/notlar/Ölçüm.md', '<./Ölçüm.md#özet>',
                       '../Ölçüm.md', '/Ölçüm.md'):
            with self.subTest(target=target):
                note['text'] = f'[ölçüm]({target})'
                self.assertEqual(runtime.rejected_dependents([rejected, note]), ([], []))
        for target in ('../other/notlar/Ölçüm.md', '/other/notlar/Ölçüm.md', 'Ölçüm.md'):
            with self.subTest(target=target):
                note['text'] = f'[ölçüm]({target})'
                found, ambiguous = runtime.rejected_dependents([rejected, note])
                self.assertEqual([row['rejected_id'] for row in found], ['r'])
                self.assertFalse(ambiguous)

    def test_rejected_dependents_never_falls_back_to_basename_for_qualified_paths(self):
        rejected = {'id': 'rej', 'source': 'inferences/pricing.md', 'kind': 'inference',
                    'validity': 'rejected', 'text': 'Old claim'}
        valid_sub = {'id': 'cur', 'source': 'archive/docs/pricing.md', 'kind': 'note',
                     'text': 'Current pricing'}
        note_other = {'id': 'n1', 'source': 'notes/plan.md',
                      'text': 'See [doc](../docs/pricing.md), [[other/pricing]], and [[./pricing]].'}
        self.assertEqual(runtime.rejected_dependents([rejected, note_other]), ([], []))

        note_suffix = {'id': 'n2', 'source': 'notes/summary.md', 'text': 'See [[docs/pricing]].'}
        self.assertEqual(runtime.rejected_dependents([rejected, valid_sub, note_suffix]), ([], []))

        note_rel = {'id': 'n3', 'source': 'notes/rel.md', 'text': 'See [[../inferences/pricing]].'}
        dependents, ambiguous = runtime.rejected_dependents([rejected, valid_sub, note_rel])
        self.assertEqual([(row['source'], row['rejected_id']) for row in dependents], [('notes/rel.md', 'rej')])
        self.assertEqual(ambiguous, [])

        note_bare = {'id': 'n4', 'source': 'notes/bare.md', 'text': 'See [[pricing]].'}
        dependents, ambiguous = runtime.rejected_dependents([rejected, valid_sub, note_bare])
        self.assertEqual(dependents, [])
        self.assertEqual([(row['source'], row['candidates']) for row in ambiguous],
                         [('notes/bare.md', ['archive/docs/pricing.md', 'inferences/pricing.md'])])

    def test_a_markdown_link_as_obsidian_writes_it_finds_the_rejected_note(self):
        rejected = {'id': 'rej', 'source': 'kararlar/Karar.md', 'kind': 'inference', 'validity': 'rejected', 'text': 'Old'}

        def cited(link, *others):
            note = {'id': 'n', 'source': 'notlar/plan.md', 'text': f'See {link}.'}
            return [[row['link'] for row in found] for found in runtime.rejected_dependents([rejected, note, *others])]

        for link in ('[Karar](Karar.md)', '[Karar](kararlar/Karar.md)', '[Karar](<kararlar/Karar.md>)', '[Karar](../kararlar/Karar.md)'):
            self.assertEqual(cited(link), [[link], []], link)
        for link in ('[Karar](./Karar.md)', '[Karar](../notlar/Karar.md)', '[Karar](eski/Karar.md)'):
            self.assertEqual(cited(link), [[], []], link)
        rejected['source'] = 'proje/kararlar/Karar.md'  # the end of the path, as in [[kararlar/Karar]]
        self.assertEqual(cited('[Karar](kararlar/Karar.md)'), [['[Karar](kararlar/Karar.md)'], []])
        # The note beside the citing one is the target, two notes of that name elsewhere are ambiguous.
        beside, other = ({'id': name, 'source': f'{name}/Karar.md', 'text': 'Current'} for name in ('notlar', 'eski'))
        self.assertEqual(cited('[Karar](Karar.md)', beside), [[], []])
        self.assertEqual(cited('[Karar](Karar.md)', other), [[], ['[Karar](Karar.md)']])

    def test_canonically_equivalent_basenames_are_ambiguous(self):
        self.ingest('old', QUERY, 'north/Ölçüm.md')
        self.ingest('other', QUERY, 'south/O\u0308lçüm.md')
        self.ingest('new', 'Yeni karar.', 'north/new.md', supersedes=['O\u0308lçüm'])
        retired, dead = self.resolved()
        self.assertEqual(retired, set())
        self.assertEqual([(item['value'], item['reason']) for item in dead],
                         [('O\u0308lçüm', AMBIGUOUS)])

    def test_self_reference_and_unknown_link_are_reported_not_applied(self):
        self.ingest('md-self', 'Zirkon kovası tek karar.', 'knowledge/self.md', supersedes=['[[self#Karar]]'])
        self.ingest('md-dead', 'Zirkon kovası ikinci karar.', 'knowledge/dead.md', supersedes=['[[yok-boyle-not]]'])
        retired, dead = self.resolved()
        self.assertEqual(retired, set())
        self.assertEqual({(item['id'], item['reason']) for item in dead},
                         {('md-self', 'supersedes reference points to the note itself'),
                          ('md-dead', UNRESOLVED)})

    def test_untrusted_note_cannot_retire_and_dotted_name_resolves(self):
        self.ingest('old', 'Zirkon kovası v1.2 planı.', 'knowledge/plan v1.2.md')
        self.ingest('clip', 'Kırpılmış sayfa.', 'inbox/clip.md', trust='untrusted', supersedes=['[[plan v1.2]]'])
        self.assertEqual(self.resolved()[0], set())
        self.ingest('new', 'Zirkon kovası v1.3 planı.', 'knowledge/plan v1.3.md', supersedes=['[[plan v1.2]]'])
        self.assertEqual(self.resolved()[0], {'old'})

    def test_a_cycle_retires_nothing_and_its_members_stay_searchable(self):
        for number, (edges, retired, cyclic) in enumerate((
                ({'a': 'b', 'b': 'a'}, set(), {('a', 'b'), ('b', 'a')}),
                ({'a': 'b', 'b': 'c', 'c': 'a'}, set(), {('a', 'b'), ('b', 'c'), ('c', 'a')}),
                # c -> a is not on the cycle, so it still retires a.
                ({'a': 'b', 'b': 'a', 'c': 'a'}, {'a'}, {('a', 'b'), ('b', 'a')}),
                ({'old': None, 'new': 'old'}, {'old'}, set()))):
            with self.subTest(edges=edges):
                self.store = runtime.MemoryStore(self.root / f'store-{number}', self.vault)
                for id, target in edges.items():
                    self.ingest(id, f'Zirkon kovası {id} kararı.', f'knowledge/{id}.md',
                                supersedes=[target] if target else [])
                found, dead = self.resolved()
                self.assertEqual(found, retired)
                self.assertEqual({(item['id'], item['value'], item['reason']) for item in dead},
                                 {(id, target, CYCLE) for id, target in cyclic})
                records = self.store.retrieve('zirkon kovası karar')['records']
                self.assertEqual({record['id'] for record in records}, edges.keys() - retired)


class ResolutionOrderTest(unittest.TestCase):
    @staticmethod
    def resolve(value, source, *targets):
        records = [{'id': ident, 'source': path, 'text': 'x'} for ident, path in targets]
        records.append({'id': 'new', 'source': source, 'text': 'x', 'supersedes': [value]})
        retired, dead = runtime.resolve_supersedes(records)
        return retired, [issue['reason'] for issue in dead]

    def test_relative_references_resolve_from_the_citing_note_by_exact_path(self):
        plan, twin = ('t', 'a/Plan.md'), ('c', 'c/Plan.md')
        for value, source in (('./Plan', 'a/new.md'), ('[[./Plan#Kapsam]]', 'a/new.md'),
                              ('../a/Plan.md', 'a/new.md'), ('../a/Plan.md', 'b/new.md'),
                              (r'.\Plan.md', 'a/new.md'), ('./a/Plan', 'new.md')):
            with self.subTest(value=value, source=source):
                self.assertEqual(self.resolve(value, source, plan, twin), ({'t'}, []))
        for value, source in (('./Plan', 'b/new.md'), ('../../Plan', 'a/new.md'), ('../Plan', 'new.md'),
                              ('./', 'a/new.md'), ('..', 'a/new.md')):
            with self.subTest(value=value, source=source):
                self.assertEqual(self.resolve(value, source, plan), (set(), [UNRESOLVED]))

    def test_turkish_dotted_and_dotless_i_in_a_folder_are_reported_not_folded(self):
        for value, stored in (('iş/Plan', 'a/İş/Plan.md'), ('ısı/Plan', 'a/ISI/Plan.md'),
                              ('İş/Plan', 'a/iş/Plan.md')):
            with self.subTest(value=value):
                self.assertEqual(self.resolve(value, 'b/new.md', ('t', stored)),
                                 (set(), [UNRESOLVED]))
        self.assertEqual(self.resolve('İş/Plan', 'b/new.md', ('t', 'a/İş/Plan.md')), ({'t'}, []))

    def test_mixed_case_trailing_folders_match_only_notes_ending_that_way(self):
        kept, other = ('t', 'knowledge/kavramlar/Plan.md'), ('o', 'south/Plan.md')
        for value in ('/KAVRAMLAR/plan.MD', 'KAVRAMLAR/plan.MD', '[[Kavramlar/PLAN]]'):
            with self.subTest(value=value):
                self.assertEqual(self.resolve(value, 'b/new.md', kept, other), ({'t'}, []))
                # Two notes ending in kavramlar/plan: retire nothing rather than lint's shortest path.
                self.assertEqual(self.resolve(value, 'b/new.md', kept, other, ('k2', 'arsiv/Kavramlar/plan.md')),
                                 (set(), [AMBIGUOUS]))

    def test_bare_name_prefers_the_canonically_equal_root_path(self):
        root, other = ('root', 'Ö.md'), ('o', 'other/Ö.md')
        self.assertEqual(self.resolve('Ö', 'b/new.md', root, other), ({'root'}, []))
        self.assertEqual(self.resolve('Ö', 'b/new.md', other, ('o2', 'more/Ö.md')),
                         (set(), [AMBIGUOUS]))

    def test_a_bare_name_follows_the_current_index_and_explicit_targets_do_not(self):
        new, old = 'notes/plan-v2.md', ('n-old', 'notes/plan.md')
        other, root = ('n-other', 'archive/plan.md'), ('n-root', 'plan.md')
        self.assertEqual(self.resolve('plan.md', new, old), ({'n-old'}, []))
        self.assertEqual(self.resolve('plan.md', new, old, other), (set(), [AMBIGUOUS]))
        # In the vault root the bare value is the exact path of another note; MARKDOWN.md names this limit.
        self.assertEqual(self.resolve('plan.md', new, old, root), ({'n-root'}, []))
        for value in ('n-old', 'notes/plan.md', 'notes/plan', '[[notes/plan]]'):
            with self.subTest(value=value):
                self.assertEqual(self.resolve(value, new, old, other, root), ({'n-old'}, []))

    def test_6000_note_acyclic_chain_resolves(self):
        records = [{'id': 'n%d' % i, 'source': 'knowledge/n%d.md' % i,
                    'supersedes': ['n%d' % (i + 1)] if i < 5999 else []}
                   for i in range(6000)]
        retired, dead = runtime.resolve_supersedes(records)
        self.assertEqual(retired, {'n%d' % i for i in range(1, 6000)})
        self.assertEqual(dead, [])


class HumanSupersedesTest(unittest.TestCase):
    def report(self, issues, count=None):
        count = len(issues) if count is None else count
        return {'status': 'succeeded', 'supersedes_issues': issues, 'supersedes_issue_count': count,
                'supersedes': {'dead': issues, 'dead_count': count, 'truncated': count > len(issues)}}

    def test_both_presenters_show_bounded_sanitized_issue_details_and_full_count(self):
        issues = [{'source': 'notes/plan\n\x1b[31m\u202e.md', 'value': 'plan\r\n\x07\u202d.md',
                   'reason': AMBIGUOUS},
                  {'source': 'notes/missing.md', 'value': 'missing', 'reason': UNRESOLVED},
                  {'source': 'notes/self.md', 'value': 'self',
                   'reason': 'supersedes reference points to the note itself'},
                  {'source': 'HIDDEN_FOURTH_SOURCE', 'value': 'FOURTH_VALUE', 'reason': UNRESOLVED}]
        result = self.report(issues, count=25)
        before = json.dumps(result)
        for command in ('sync', 'doctor'):
            with self.subTest(command=command):
                text = entry.human_result(result, command)
                self.assertIn('25 ' + NOTICE, text)
                self.assertIn('notes/plan / ?[31m?.md -> plan / ??.md', text)
                for phrase in ('birden fazla', 'hedef bulunamadı', 'kendisine', '+22', '--json'):
                    self.assertIn(phrase, text)
                for control in ('HIDDEN_FOURTH_SOURCE', 'FOURTH_VALUE', '\x1b', '\x07', '\r', '\u202d', '\u202e'):
                    self.assertNotIn(control, text)
        self.assertEqual(json.dumps(result), before)

    def test_large_fields_and_future_reason_are_bounded_without_inventing_a_target(self):
        result = self.report([{'source': 's' * 10000, 'value': 'v' * 10000, 'reason': 'r' * 10000}])
        for command in ('sync', 'doctor'):
            text = entry.human_result(result, command)
            self.assertIn(NOTICE, text)
            self.assertIn('...', text)
            self.assertLess(len(text), 1600)
            for char in 'svr':
                self.assertNotIn(char * 161, text)

    def test_cycle_reason_is_presentable_without_changing_the_resolver(self):
        result = self.report([{'source': 'notes/a.md', 'value': 'b', 'reason': CYCLE}])
        for command in ('sync', 'doctor'):
            self.assertIn('döngünün parçası', entry.human_result(result, command))

    def test_healthy_reports_and_other_commands_stay_quiet(self):
        for result in ({'status': 'succeeded'}, self.report([])):
            for command in ('sync', 'doctor'):
                self.assertNotIn('Supersedes uyarısı', entry.human_result(result, command))
        result = self.report([{'source': 'notes/new.md', 'value': 'old', 'reason': UNRESOLVED}])
        result.update(records=[], abstained=True)
        self.assertNotIn('Supersedes uyarısı', entry.human_result(result, 'context'))


class InstalledVaultTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(ScratchDirectory(prefix='v3-supersedes-'))).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = isolated_env(root / 'home')
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def note(self, source, id=None, body=None, **meta):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = dict(meta, id=id) if id else meta
        header = json.dumps(meta, ensure_ascii=False)
        path.write_text(f'---\n{header}\n---\n{body or f"{NOTE_QUERY}: {id}"}\n', encoding='utf-8')

    def output(self, *args, process=False):
        done = (run_python(self.vault / 'beyin.py', args, self.vault, self.env) if process else
                beyin_here(self.vault, self.env, *args))
        self.assertEqual((done.returncode, done.stderr), (0, b''))
        return done.stdout.decode('utf-8')

    def cli(self, *args, **options):
        return json.loads(self.output(*args, '--json', **options))

    def active(self):
        return {record['id'] for record in self.cli('context', NOTE_QUERY, '--no-sync')['records']}

    def turn(self, prompt):
        payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'supersedes', 'prompt': prompt,
                   'cwd': str(self.vault)}
        result = run_python(patient_hook(self.vault.parent, self.vault / '.claude/scripts/beyin_v3_hook.py'),
                            ['--vault', self.vault, '--state', self.state, '--harness', 'claude'],
                            self.vault, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = json.loads(result.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')
        self.assertNotIn('Supersedes uyarısı', text)
        self.assertNotIn('needs attention', text)
        return text

    def test_a_turn_delivers_only_the_notes_that_are_not_retired(self):
        self.note('notes/route-v1.md', body='Account routing rule: first account first.', kind='decision',
                  status='superseded')
        self.note('notes/route-v2.md', body='Account routing rule: second account first.', kind='decision')
        self.note('notes/route-v3.md', body='Account routing rule: third account first.', kind='decision',
                  supersedes=['notes/route-v2'])
        self.note('notes/aktif.md', body='Account routing rule ledger is kept here.', status='aktif')
        self.note('notes/self.md', body='Account routing rule owner note.', supersedes=['[[self]]'])
        sync = self.cli('sync', process=True)
        self.assertEqual(sync['status'], 'succeeded')
        self.assertEqual([(item['source'], item['reason']) for item in sync['supersedes_issues']],
                         [('notes/self.md', 'supersedes reference points to the note itself')])
        text = self.turn('account routing rule')
        for source in ('notes/route-v3.md', 'notes/aktif.md', 'notes/self.md'):
            self.assertIn(source, text)
        for source in ('notes/route-v1.md', 'notes/route-v2.md'):
            self.assertNotIn(source, text)
        before = snapshot(self.state)
        self.assertEqual(self.cli('doctor', process=True)['supersedes']['dead_count'], 1)
        self.assertEqual(snapshot(self.state), before, 'doctor must not write')

    def test_an_added_namesake_is_reported_until_the_reference_names_one_note(self):
        self.note('notes/plan.md', 'n-old')
        self.note('notes/plan-v2.md', 'n-new', supersedes=['plan.md'])
        self.assertEqual(self.cli('sync')['status'], 'succeeded')
        self.assertEqual(self.active(), {'n-new'})

        self.note('other/plan.md', 'n-other')
        sources = snapshot(self.vault)
        result = self.cli('sync')
        issue = {'id': 'n-new', 'source': 'notes/plan-v2.md', 'value': 'plan.md', 'reason': AMBIGUOUS}
        self.assertEqual((result['status'], result['warnings'], result['conflicts']), ('succeeded', [], []))
        self.assertEqual((result['supersedes_issue_count'], result['supersedes_issues']), (1, [issue]))
        self.assertEqual(self.active(), {'n-old', 'n-new', 'n-other'})
        state = snapshot(self.state)
        doctor = self.cli('doctor')
        self.assertEqual(doctor['status'], 'never_seen')
        self.assertEqual(doctor['supersedes'], {'dead_count': 1, 'dead': [issue], 'truncated': False})
        texts = [self.output('doctor', '--human')]
        self.assertEqual(snapshot(self.state), state, 'doctor stays read-only')
        texts.append(self.output('sync', '--human'))
        for text in texts:
            self.assertIn('1 ' + NOTICE, text)
            self.assertIn('notes/plan-v2.md -> plan.md', text)
            self.assertIn('birden fazla notla eşleşiyor', text)
            self.assertIn('yeniden bağlama girebilir', text)
            self.assertIn('açık id veya tam kasa yolu', text)
        self.assertNotIn('Supersedes uyarısı', self.output('context', NOTE_QUERY, '--human'))
        self.turn(NOTE_QUERY)
        self.assertEqual(snapshot(self.vault), sources)

        for reference in ('notes/plan.md', 'n-old'):
            with self.subTest(reference=reference):
                self.note('notes/plan-v2.md', 'n-new', supersedes=[reference])
                sources = snapshot(self.vault)
                result = self.cli('sync')
                self.assertEqual(result['status'], 'succeeded')
                self.assertNotIn('supersedes_issues', result)
                self.assertEqual(self.active(), {'n-new', 'n-other'})
                self.assertEqual(self.cli('doctor')['supersedes']['dead_count'], 0)
                for command in ('sync', 'doctor'):
                    self.assertNotIn('Supersedes uyarısı', self.output(command, '--human'))
                self.assertEqual(snapshot(self.vault), sources)

    def test_the_answer_of_note_create_names_a_replacement_that_retires_nothing(self):
        self.note('notes/kargo.md', 'n-old')
        request = self.vault / '.beyin-note-write/istek.json'
        request.parent.mkdir(exist_ok=True)
        for source, target, said in (('notes/kargo-2.md', 'notes/kargoo.md', [('notes/kargoo.md', UNRESOLVED)]),
                                     ('notes/kargo-3.md', 'notes/kargo.md', [])):
            with self.subTest(target=target):
                request.write_text(json.dumps({'source': source, 'text': NOTE_QUERY,
                                               'metadata': {'kind': 'decision', 'supersedes': [target]}}), encoding='utf-8')
                result = self.cli('note-create', '--file', str(request))
                self.assertEqual(result['status'], 'succeeded')
                self.assertEqual([(item['value'], item['reason']) for item in result['warnings']], said)
                self.assertEqual(result['source_sync']['warning_count'], len(said))
                self.assertEqual('n-old' in self.active(), bool(said))

    def test_references_that_resolve_to_nothing_stay_informational(self):
        self.note('a/İş/plan.md', 'n-old')
        self.note('notes/plan-v2.md', 'n-new', supersedes=['iş/plan'])  # another letter, named instead of guessed
        self.note('notes/self.md', 'n-self', supersedes=['[[self]]'])
        self.note('notes/a.md', 'a', supersedes=['b'])
        self.note('notes/b.md', 'b', supersedes=['a'])
        result = self.cli('sync')
        self.assertEqual((result['status'], result['supersedes_issue_count']), ('succeeded', 4))
        self.assertEqual({(issue['id'], issue['reason']) for issue in result['supersedes_issues']},
                         {('n-new', UNRESOLVED), ('n-self', 'supersedes reference points to the note itself'),
                          ('a', CYCLE), ('b', CYCLE)})
        self.assertIn({'id': 'n-new', 'source': 'notes/plan-v2.md', 'value': 'iş/plan', 'reason': UNRESOLVED},
                      self.cli('doctor')['supersedes']['dead'])
        self.assertEqual(self.active(), {'n-old', 'n-new', 'n-self', 'a', 'b'})
        for name in 'ab':
            self.note(f'notes/{name}.md', name)
        self.cli('sync')
        for command in ('sync', 'doctor'):
            text = self.output(command, '--human')
            self.assertIn('2 ' + NOTICE, text)
            self.assertIn('notes/plan-v2.md -> iş/plan', text)
            self.assertIn('hedef bulunamadı', text)
            self.assertIn('notun kendisine işaret ediyor', text)
        self.note('notes/plan-v2.md', 'n-new', supersedes=['İş/plan'])
        self.assertEqual(self.cli('sync')['supersedes_issue_count'], 1)
        self.assertEqual(self.active(), {'n-new', 'n-self', 'a', 'b'})


if __name__ == '__main__':
    unittest.main()
