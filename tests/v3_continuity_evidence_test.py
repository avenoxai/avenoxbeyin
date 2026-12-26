"""Continuity: a follow-up inherits only the passage the session received, from a source that is still the same.

Also the bounds on what a foreground follow-up reads. Synthetic data only.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, isolated_env, patient_hook, run_python

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_continuity as continuity
import beyin_v3_sync as sync_mod

ROLLBACK = 'Quartz rollback switch uses amber profile.'
DEPLOYMENT = 'Copper deployment restart uses indigo protocol.'


def full_scan_current(store, saved):
    """Original implementation retained as an independent compatibility oracle."""
    eligible = store._retrieve('', project=saved['project'], snapshot=True,
                               limit=100000, budget_chars=10000000)['records']
    from beyin_v3_passage import pool, settings
    eligible = pool(store, eligible, exclude=settings(store.state_dir)['exclude'])
    by_id = {r['id']: r for r in eligible if not r.get('text_truncated')}
    records = []
    for ref in saved['refs']:
        if not isinstance(ref, dict):
            return []
        record = by_id.get(ref.get('id'))
        if record is None or record.get('project') != saved['project']:
            return []
        if any(record.get(k) != ref.get(k) for k in ('revision', 'source_sha256')):
            return []
        records.append(record)
    return records


class ContinuityCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-continuity-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)

    def note(self, ident, text='Quartz deployment rollback procedure.', source=None, **fields):
        path = self.vault / (source or ident + '.md')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, source=path.relative_to(self.vault).as_posix(), text=text, **fields))

    def rendered(self, query, budget=5000, store=None):
        context = (store or self.store).context_for('claude', query, strict=True, budget_chars=budget)
        return runtime.render_context(context, budget)

    def remember(self, query, delivered, session='session', now=100):
        continuity.remember(self.store, 'claude', session, query, delivered, now=now)

    def resolve(self, query, local=None, session='session', now=101, budget=5000, store=None):
        """The context for this turn and whether it is the inherited one."""
        local = runtime.pack_context([]) if local is None else local
        context, inherited = continuity.resolve(store or self.store, 'claude', session, query, local,
                                                budget_chars=budget, now=now)
        self.assertIs(context is not local, inherited)
        return context, inherited

    def saved_turn(self, session='session'):
        return continuity._path(self.store, 'claude', session)


class HookCase(ContinuityCase):
    """Turns through the hook as a client starts it; most run in this process."""

    def hook(self, event, prompt='', session='main', harness='claude', start=run_here, **fields):
        self.turns = getattr(self, 'turns', 0) + 1
        launcher = patient_hook(self.root, SCRIPTS / 'beyin_v3_hook.py')
        env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
        payload = {'hook_event_name': event, 'session_id': session, 'event_id': f'turn-{self.turns}',
                   'cwd': str(self.vault), 'prompt': prompt, **fields}
        result = start(launcher, ['--vault', self.vault, '--state', self.state, '--harness', harness],
                       self.vault, env, payload=payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.state / 'hook-error.json').exists())
        return json.loads(result.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

    def write(self, notes):
        for source, text in notes.items():
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        self.assertEqual(sync_mod.SyncEngine(self.vault, self.state).sync()['status'], 'succeeded')


class SavedTurnTest(ContinuityCase):
    def saved(self, *records, project='demo'):
        return dict(project=project, refs=[{k: row[k] for k in ('id', 'revision', 'source_sha256')}
                                           for row in records])

    def note(self, ident, **fields):
        return super().note(ident, **{'project': 'demo', 'updated_at': '2026-10-09T00:00:00Z', **fields})

    def test_a_short_hold_replaces_the_previous_anchor(self):
        from v3_file_writes_test import held
        delivered = runtime.pack_context([self.note('target')], 3, 4000)
        path = continuity._path(self.store, 'claude', 'session', create=True)
        path.write_bytes(b'{"version":2,"at":1,"project":"demo","refs":[]}')
        with held(1) as (calls, _):
            self.remember('Quartz deployment', delivered, now=1000)
        self.assertEqual(len(calls), 2)
        saved = json.loads(path.read_bytes())
        self.assertEqual((saved['at'], saved['project'], saved['refs'][0]['id']), (1000, 'demo', 'target'))

    def test_rendered_turn_anchors_the_topic_although_the_envelope_is_slim(self):
        # The hook remembers the delivered projection of render_context, not the envelope text:
        # the envelope leaves revision and source_sha256 out, the projection must keep them.
        target = self.note('target', text='Quartz deployment rollback procedure. ' * 40)
        context = self.store.retrieve('Quartz deployment rollback', project='demo', budget_chars=1500)
        text, delivered = runtime.render_context(context, 1500)
        self.assertNotIn('source_sha256', json.loads(text)['records'][0])
        self.remember('Quartz deployment rollback', delivered)
        saved = json.loads(self.saved_turn().read_text(encoding='utf-8'))
        shown = len(delivered['records'][0]['text']) - len(runtime.CONTEXT_MARKER)
        self.assertEqual(saved['refs'], [dict({k: target[k] for k in ('id', 'revision', 'source_sha256')},
                                              ranges=[[0, shown]])])
        # A second render of the projection keeps the identities too.
        again = runtime.render_context(delivered, 1500)[1]
        self.assertEqual(again['records'][0]['source_sha256'], target['source_sha256'])

    def test_concrete_anchor_followup_skips_current_and_source_reads(self):
        target = self.note('target')
        self.note('unrelated')
        self.remember('Quartz deployment rollback', dict(records=[target]))
        queries = ['WebSocket connection recovery strategy',
                   'check ' + ' '.join('novelword' + str(i) for i in range(17))]
        with patch.object(continuity, '_current', side_effect=AssertionError('unexpected current')) as current, \
                patch.object(Path, 'read_bytes', side_effect=AssertionError('unexpected source read')) as read:
            for query in queries:
                with self.subTest(query=query):
                    self.assertFalse(self.resolve(query)[1])
            current.assert_not_called()
            read.assert_not_called()

    def test_current_matches_full_scan_across_record_gates(self):
        rows = [self.note('normal'), self.note('public', visibility='public'),
                self.note('private', visibility='private'),
                self.note('untrusted-trust', trust='untrusted'),
                self.note('untrusted-boolean', trusted=False),
                self.note('untrusted-status', status='untrusted'),
                self.note('untrusted-kind', kind='untrusted'),
                self.note('rejected-validity', kind='inference', validity='rejected',
                          rejected_reason='Synthetic rejection', rejected_at='2026-10-09'),
                self.note('rejected-status', kind='preference', status='rejected'),
                self.note('superseded-visible'), self.note('superseded-private'),
                self.note('retired', status='Arşivlendi later'), self.note('stale'),
                self.note('other-project', project='other'), self.note('missing'),
                self.note('revision-changed'), self.note('hash-changed'),
                self.note('pretruncated', text_truncated=True),
                self.note('daily', source='daily/log.md'), self.note('untrusted-replacement-target'),
                self.note('stale-replacement-target'), self.note('invalid-path')]
        self.note('visible-replacement', supersedes=['[[superseded-visible]]'])
        self.note('private-replacement', visibility='private', project='other',
                  supersedes=['superseded-private'])
        self.note('untrusted-replacement', trust='untrusted', supersedes=['untrusted-replacement-target'])
        replacement = self.note('stale-replacement', supersedes=['stale-replacement-target'])
        (self.vault / replacement['source']).unlink()
        (self.vault / 'stale.md').write_text('Edited after indexing.', encoding='utf-8')
        (self.vault / 'missing.md').unlink()
        self.store.update_task('revision-changed', 1, {'title': 'Changed metadata'})
        (self.vault / 'hash-changed.md').write_text('New source bytes.', encoding='utf-8')
        changed = self.store.update_task('hash-changed', 1, {})
        # Isolate saved-hash equality: revision matches, but the saved hash is old.
        next(row for row in rows if row['id'] == 'hash-changed')['revision'] = changed['revision']
        # Simulate a damaged indexed source path without allowing the writer to create one.
        with self.store._connect() as db:
            row = next(row for row in rows if row['id'] == 'invalid-path')
            db.execute('UPDATE records SET payload=? WHERE id=?',
                       (runtime._json(dict(row, source='../outside.md')), row['id']))
        accepted = {'normal', 'public', 'untrusted-replacement-target'}
        for row in rows:
            with self.subTest(record=row['id']):
                saved = self.saved(row)
                expected = full_scan_current(self.store, saved)
                self.assertEqual([r['id'] for r in expected], [row['id']] if row['id'] in accepted else [])
                self.assertEqual(continuity._current(self.store, saved), expected)
        saved = self.saved(rows[0], rows[1], rows[-4])
        self.assertEqual(continuity._current(self.store, saved), full_scan_current(self.store, saved))
        saved = self.saved(rows[0], rows[2])
        self.assertEqual(continuity._current(self.store, saved), [])

    def test_current_preserves_explicit_project_scope_and_exact_saved_project(self):
        tagged = self.note('tagged', source='Projects/tagged.md')
        unscoped = self.note('unscoped', project='')
        # Missing project is a supported indexed form.
        with self.store._connect() as db:
            unscoped.pop('project')
            db.execute('UPDATE records SET payload=? WHERE id=?', (runtime._json(unscoped), 'unscoped'))
        (self.vault / runtime.PROJECT_SCOPES_FILE).write_text(json.dumps(
            dict(folders={'Projects': 'other'}, shared_unscoped=True)), encoding='utf-8')
        for row, project, expected_ids in ((tagged, 'demo', ['tagged']),
                                          (unscoped, 'demo', []), (unscoped, None, ['unscoped'])):
            with self.subTest(record=row['id'], project=project):
                saved = self.saved(row, project=project)
                expected = full_scan_current(self.store, saved)
                self.assertEqual([r['id'] for r in expected], expected_ids)
                self.assertEqual(continuity._current(self.store, saved), expected)

    def test_continuation_reads_only_saved_sources_and_loads_records_once(self):
        refs = [self.note('ref-' + str(i)) for i in range(continuity.MAX_REFS)]
        for i in range(20):
            self.note('unrelated-' + str(i))
        saved = self.saved(*reversed(refs))
        expected = full_scan_current(self.store, saved)
        read_bytes = Path.read_bytes
        reads = []
        def counted(path):
            reads.append(path)
            return read_bytes(path)
        with patch.object(Path, 'read_bytes', counted), \
                patch.object(self.store, '_records', wraps=self.store._records) as records:
            self.assertEqual(continuity._current(self.store, saved), expected)
            records.assert_called_once_with()
        self.assertCountEqual(reads, [self.vault / row['source'] for row in refs])
        self.assertEqual(len(reads), continuity.MAX_REFS)

    def test_large_vault_anchor_no_longer_depends_on_snapshot_packing(self):
        # The previous whole-vault snapshot packed 10M characters before looking up the
        # saved id, so a large unrelated note could clip a valid anchor. Verification is
        # now per ref, with the same gates, and unrelated files no longer matter.
        target = self.note('a-target', text='.' * 6000000)
        blocker = self.note('z-blocker', text='.' * 6000000)
        saved = self.saved(target)
        self.assertEqual(full_scan_current(self.store, saved), [])
        self.assertEqual([r['id'] for r in continuity._current(self.store, saved)], ['a-target'])
        (self.vault / blocker['source']).write_text('Stale blocker.', encoding='utf-8')
        self.assertEqual(continuity._current(self.store, saved), full_scan_current(self.store, saved))


class DeliveredPassageTest(ContinuityCase):
    """What was not delivered stays unseen, and nothing survives a change of the source or its rules."""

    def test_continuation_preserves_only_delivered_ranges_and_invalidates_changes(self):
        marker = 'Quartz rollback uses the amber switch.'
        self.note('guide', '# Overview\n\n' + 'Unrelated background. ' * 90 + '\n\n## Recovery\n\n' + marker)
        text, delivered = self.rendered('quartz rollback switch', 1800)
        self.assertIn(marker, text)
        self.remember('quartz rollback switch', delivered)
        follow, inherited = self.resolve('bunu detaylandır', budget=1800)
        self.assertTrue(inherited)
        shown = runtime.render_context(follow, 1800)[0]
        self.assertIn(marker, shown)
        self.assertNotIn('Unrelated background.', shown)
        (self.vault / 'guide.md').write_text('Quartz rollback has changed.', encoding='utf-8')
        self.assertFalse(self.resolve('bunu detaylandır', budget=1800, now=102)[1])
        self.store.update_task('guide', 1, {'text': 'Quartz rollback has changed.'})
        self.assertFalse(self.resolve('bunu detaylandır', budget=1800, now=103)[1])

    def test_continuation_rechecks_current_exclusions(self):
        self.note('guide', 'Quartz rollback switch is amber.', source='archive/guide.md')
        self.remember('quartz rollback switch', self.rendered('quartz rollback switch', 3000)[1])
        (self.state / 'retrieval.json').write_text(json.dumps({'strict_exclude': ['ARCHIVE/']}), encoding='utf-8')
        self.assertFalse(self.resolve('bunu detaylandır', budget=3000)[1])

    def test_clipped_delivery_does_not_anchor_unseen_text_or_store_content(self):
        self.note('guide', '# Manual\n\n' + 'Quartz rollback switch. ' * 100, title='guide')
        query = 'quartz rollback switch'
        delivered = self.rendered(query, 1100)[1]
        self.assertTrue(delivered['records'])
        self.assertTrue(delivered['records'][0]['text'].endswith(runtime.CONTEXT_MARKER))
        self.remember(query, delivered)
        saved = self.saved_turn().read_text(encoding='utf-8')
        for text in ('Quartz', 'Manual', query):
            self.assertNotIn(text, saved)
        follow, inherited = self.resolve('bunu detaylandır')
        self.assertTrue(inherited)
        # More room in the follow-up cannot reveal characters omitted on the first turn.
        self.assertEqual(follow['records'][0]['text'],
                         delivered['records'][0]['text'][:-len(runtime.CONTEXT_MARKER)])
        self.assertNotIn('variants', runtime.render_context(follow, 5000)[0])

    def test_legacy_and_malformed_ranges_fall_back_to_local_context(self):
        self.note('guide', 'Quartz rollback switch is amber.')
        self.remember('quartz rollback switch', self.rendered('quartz rollback switch', 3000)[1])
        path = self.saved_turn()
        original = json.loads(path.read_text(encoding='utf-8'))
        self.assertTrue(self.resolve('bunu detaylandır')[1])
        for version, ranges in ((2, [[-1, 4]]), (2, [[0, 99999]]), (2, [[True, 4]]), (2, [[5, 3]]),
                                (2, [[0, 4], [2, 6]]), (2, []), (1, original['refs'][0]['ranges'])):
            with self.subTest(version=version, ranges=ranges):
                value = dict(original, version=version, refs=[dict(original['refs'][0], ranges=ranges)])
                path.write_text(json.dumps(value), encoding='utf-8')
                self.assertFalse(self.resolve('bunu detaylandır')[1])


class FollowUpTopicTest(ContinuityCase):
    """A session that received the rollback section of a manual, not its deployment section."""

    def setUp(self):
        super().setUp()
        # Whole-source spare-room delivery is valid: the text between is larger than the envelope.
        self.note('guide', f'# Manual\n\n## Rollback\n\n{ROLLBACK}\n\n## Background\n\n'
                  + 'Unrelated furniture records. ' * 240 + f'\n\n## Deployment\n\n{DEPLOYMENT}\n', title='Manual')
        text, delivered = self.rendered('quartz rollback switch')
        self.assertIn(ROLLBACK, text)
        self.assertNotIn(DEPLOYMENT, text)
        self.remember('quartz rollback switch', delivered)

    def assertInherits(self, query, wanted=ROLLBACK, other=DEPLOYMENT):
        context, inherited = self.resolve(query)
        self.assertTrue(inherited, query)
        text = runtime.render_context(context, 5000)[0]
        self.assertIn(wanted, text)
        self.assertNotIn(other, text)

    def test_new_section_words_keep_current_local_evidence(self):
        query = 'copper deployment anlat'
        local = self.store.context_for('claude', query, strict=True, budget_chars=5000)
        result, inherited = self.resolve(query, local)
        self.assertFalse(inherited)
        self.assertIn(DEPLOYMENT, runtime.render_context(result, 5000)[0])

    def test_a_reference_or_a_delivered_word_preserves_the_delivered_passage(self):
        # Pronoun commands need no word from the old excerpt; "amber switch" stands in it.
        for query in ('bunu detaylandır', 'şunu kontrol et', 'explain this', 'amber switch anlat',
                      unicodedata.normalize('NFD', 'Şuna da bak.'), 'Şuna da bak.', 'Onu da yapar mısın?',
                      'Bunu biraz daha açar mısın?', 'Şimdi bunu tekrar dene', 'bunları da uygula',
                      'lütfen, onu bir daha anlat', 'Onu da kontrol eder misin?', 'Şuna da bir bakabilir misin?'):
            with self.subTest(query=query):
                self.assertInherits(query)

    def test_reference_missing_saved_project_is_not_an_unscoped_anchor(self):
        path = self.saved_turn()
        marker = json.loads(path.read_text(encoding='utf-8'))
        self.assertIsNone(marker.pop('project'))
        path.write_text(json.dumps(marker), encoding='utf-8')
        self.assertFalse(self.resolve('onu da yap')[1])

    def test_plain_commands_do_not_swallow_names_or_other_tasks(self):
        for query in (unicodedata.normalize('NFD', 'Bunu da açar mısın?'), 'bunu aç', 'bunu da', 'onu da kontrol et',
                      'buna bir bak', 'Şunu detaylandır!'):
            self.assertTrue(continuity.reference_only(query), query)
        for query in ('Bunu.md aç', 'bunu-yap', 'Bunu da yap ADR-0007', 'ONU da yap',
                      'Sunu aç', 'bunu aç 2', 'onu da kur', 'onu', 'test et', 'buna test yap',
                      'bu arada başka konu', 'bunu da yap https://example.org', 'bunu /yap',
                      'bu konuyu açıkla', 'bunu da yap!\nyeni konu', 'bunu “aç”', 'onu da sil',
                      'önce bunu yap, sonra teyit formunu doldur', 'bunu' + ' da' * 100 + ' yap'):
            self.assertFalse(continuity.reference_only(query), query)

    def test_identifiers_and_quoted_words_do_not_inherit_after_token_folding(self):
        for query in ('Sunu aç', 'sunu göster', 'ONU kontrol et', 'ONU da yap', 'bunu “aç”',
                      'Bunu /yap', 'bunu + yap', 'Bunu.md aç', 'bunu-yap', 'bunu.aç', 'bunu aç 2',
                      'Bunu 東京 aç', 'Bunu Δ aç', 'Bunu WHO aç', 'bunu da yap AC', 'teşekkür ederim'):
            with self.subTest(query=query):
                self.assertFalse(self.resolve(query)[1])

    def test_ambiguous_or_unverified_change_forgets_the_previous_topic(self):
        def put(name, body):
            self.note(name, body, title=name)
            return next(r for r in self.store._records() if r['id'] == name)

        optic = put('optic', 'ONU kontrol et. Kutusu mavi.')
        slides = put('slides', 'Sunu aç. Kapak turuncu.')
        pronoun = put('pronoun', 'Onu kontrol et, şunu aç.')
        compound = put('compound', 'ONU-12 ve Sunu.md için durum.')
        original = self.rendered('quartz rollback switch')[1]
        for query, records in (('ONU kontrol et', [pronoun]), ('Sunu aç', [pronoun]),
                               ('ONU kontrol et', [compound]), ('Sunu aç', [compound]),
                               ('ONU kontrol et', [optic, pronoun]), ('Sunu aç', [slides, pronoun]),
                               ('kontrol et', [optic]), ('aç', [slides]),
                               ('yeni iş', [{'id': 'missing-proof', 'text': 'new'}])):
            with self.subTest(query=query, ids=[r['id'] for r in records]):
                self.remember('quartz rollback switch', original)
                self.assertTrue(self.resolve('Onu da yap.')[1])
                self.remember(query, {'records': records}, now=101)
                self.assertFalse(self.resolve('Onu da yap.')[1])

    def test_shouting_generic_commands_does_not_turn_pronouns_into_names(self):
        commands = ('BUNU KONTROL ET', 'ŞUNU AÇ', 'BUNU da yap', 'CHECK THIS',
                    'CHECK THAT', 'APPLY THIS', 'SAME check', 'THEN check')
        self.note('quotes', ' '.join(commands), title='Commands')
        row = next(r for r in self.store._records() if r['id'] == 'quotes')
        for i, query in enumerate(commands):
            with self.subTest(query=query):
                self.remember(query, {'records': [row]}, session=f'shout-{i}')
                self.assertFalse(self.resolve('Onu da yap.', session=f'shout-{i}')[1])

    def test_a_failed_topic_replacement_cannot_silently_restore_the_old_note(self):
        text, delivered = self.rendered('copper deployment restart')
        self.assertIn(DEPLOYMENT, text)
        self.assertNotIn(ROLLBACK, text)
        with patch.object(continuity.os, 'replace', side_effect=OSError('temporary failure')):
            self.remember('copper deployment restart', delivered, now=101)
        self.assertFalse(self.resolve('Onu da yap.')[1])

    def test_failed_replacement_keeps_a_newer_successful_turn(self):
        early = self.rendered('quartz rollback switch')[1]
        latest = self.rendered('copper deployment restart')[1]
        replace = os.replace

        def write_newer_then_fail(*args):
            with patch.object(continuity.os, 'replace', replace):
                self.remember('copper deployment restart', latest, now=101)
            raise OSError('earlier write failed')

        with patch.object(continuity.os, 'replace', side_effect=write_newer_then_fail):
            self.remember('quartz rollback switch', early)
        self.assertInherits('Onu da yap.', wanted=DEPLOYMENT, other=ROLLBACK)

    def test_only_the_delivered_text_can_confirm_a_literal_topic(self):
        self.note('cable', 'Onu kontrol et.\n\n' + 'Ara not. ' * 700 + '\n\nONU cihazı.', title='ONU')
        cable = next(r for r in self.store._records() if r['id'] == 'cable')
        partial = dict(cable, text='Onu kontrol et.', text_truncated=True)
        self.remember('ONU kontrol et', {'records': [partial]}, now=101)
        self.assertFalse(self.resolve('Şuna da bak.')[1])


class NoteTitleTest(ContinuityCase):
    def test_non_string_frontmatter_title_keeps_continuity_working(self):
        for number, (header, title) in enumerate((
                ('title:', None), ('title: 2026', 2026), ('{"title": null}', None), ('title: 0', 0),
                ('{"title": 0.0}', 0.0), ('title: false', False))):
            with self.subTest(header=header):
                vault = self.root / f'titled-{number}'
                vault.mkdir()
                (vault / 'guide.md').write_text(f'---\n{header}\n---\n\n{ROLLBACK}\n', encoding='utf-8')
                (vault / 'deploy.md').write_text('# Deploy\n\n' + DEPLOYMENT + '\n', encoding='utf-8')
                engine = sync_mod.SyncEngine(vault, self.root / f'titled-state-{number}')
                synced = engine.sync()
                self.assertEqual((synced['status'], synced['warnings']), ('succeeded', []))
                stored = next(r for r in engine.store._records() if r['source'] == 'guide.md')
                self.assertEqual(stored['title'], title)
                delivered = self.rendered('quartz rollback switch', store=engine.store)[1]
                continuity.remember(engine.store, 'claude', 'session', 'quartz rollback switch', delivered, now=100)

                # A missing title must not become the text "None" and make "none" look familiar.
                for query, familiar in (('bunu detaylandır', True), ('copper deployment anlat', False),
                                        (f'{title} detaylandır', title is not None), ('none anlat', False)):
                    result, inherited = self.resolve(query, store=engine.store)
                    self.assertEqual(inherited, familiar, query)
                    if familiar:
                        self.assertIn(ROLLBACK, runtime.render_context(result, 5000)[0])


class HookTurnsTest(HookCase):
    def test_unanchored_or_changed_source_never_turns_a_pronoun_into_a_search_topic(self):
        self.write({
            'guide.md': ROLLBACK,
            'fiber.md': 'ONU fiber cihaz ayarı. Onu da yap, bunu aç ve onu kontrol et. FIBERPROOF',
            'slides.md': 'Sunu aç ve sunu göster komutları. SLIDEPROOF',
            'other.md': 'Bunu biraz daha açar mısın? Onu da yap. OTHERPROOF',
            **{f'other{n}.md': f'Yeşil bahçe serası ve kargo teslimi {n}.' for n in range(12)}})

        def send(prompt, session='main', **options):
            return self.hook('UserPromptSubmit', prompt, session, **options)

        self.assertIn(ROLLBACK, send('quartz rollback switch', start=run_python))
        self.assertNotIn('PROOF', send('onu da yap', 'other'))
        self.assertIn(ROLLBACK, send('Bunu biraz daha açar mısın?'))
        for session, prompt, marker in (('fiber', 'ONU kontrol et', 'FIBERPROOF'), ('slides', 'Sunu aç', 'SLIDEPROOF')):
            self.assertIn(ROLLBACK, send('quartz rollback switch', session))
            for text in (prompt, 'Onu da yap.'):
                shown = send(text, session)
                self.assertNotIn(ROLLBACK, shown)
                self.assertIn(marker, shown)
        (self.vault / 'guide.md').write_text('Replaced before sync.', encoding='utf-8')
        answer = send('Onu da yap.')
        self.assertNotIn(ROLLBACK, answer)
        self.assertNotIn('PROOF', answer)
        self.assertIn('FIBERPROOF', send('ONU fiber cihaz ayarı'))

    def test_folder_change_blocks_scoped_inheritance_but_not_shared_notes(self):
        self.write({
            '.beyin-projects.json': json.dumps(
                {'folders': {'Projects/garden': 'garden', 'Projects/harbor': 'harbor'}}),
            'Projects/harbor/keep.txt': '',
            'Projects/garden/design.md':
                '---\nid: sector\nproject: garden\n---\nOrchid terrace design. GARDENPROOF',
            'Projects/garden/mapped.md': 'Ginkgo bronze butterfly. MAPPEDPROOF',
            'guide.md': 'Winter plum calendar. GLOBALPROOF'})

        def ask(session, folder, prompt, project=None):
            return self.hook('UserPromptSubmit', prompt, session, 'codex', project=project,
                             cwd=str(self.vault / 'Projects' / folder))

        for session, topic, proof, folder, explicit, keep in (
                ('same', 'Orchid terrace design', 'GARDENPROOF', 'garden', None, True),
                ('new', 'Orchid terrace design', 'GARDENPROOF', 'harbor', None, False),
                ('override', 'Orchid terrace design', 'GARDENPROOF', 'harbor', 'garden', True),
                ('mapped', 'Ginkgo bronze butterfly', 'MAPPEDPROOF', 'garden', None, True),
                ('switch', 'Ginkgo bronze butterfly', 'MAPPEDPROOF', 'harbor', None, False),
                ('common', 'Winter plum calendar', 'GLOBALPROOF', 'harbor', None, True)):
            with self.subTest(session=session):
                self.assertIn(proof, ask(session, 'garden', topic))
                self.assertEqual(proof in ask(session, folder, 'Şuna da bak.', explicit), keep)

    def test_hook_followup_does_not_crash_when_anchored_note_has_empty_yaml_title(self):
        self.write({'guide.md': f'---\ntitle:\n---\n\n{ROLLBACK}\n', 'deploy.md': f'# Deploy\n\n{DEPLOYMENT}\n'})
        for prompt, wanted in (('quartz rollback switch', ROLLBACK), ('bunu detaylandır', ROLLBACK),
                               ('copper deployment anlat', DEPLOYMENT)):
            shown = self.hook('UserPromptSubmit', prompt)
            self.assertIn(wanted, shown)
            self.assertNotIn('V3 source sync failed or conflicted', shown)

    def test_plain_undated_notes_do_not_open_a_session(self):
        # The opening adds the newest notes by `updated`; plain Obsidian notes have no such field and
        # were ordered by the hash of their path, so the same three opened every session.
        self.write({
            **{f'Ev/not {number}.md': f'TARİHSİZ {number} eski fatura.\n' for number in range(12)},
            'Ev/dün.md': '---\nupdated: 2026-01-02\n---\nTARİHLİ not.\n',
            'Ev/bekleyen.md': '---\nstatus: waiting\n---\nBEKLEYEN usta cevabı.\n',
            'tasks/fatura.md': '---\nstatus: active\ndue_at: 2026-01-01\n---\nGÖREV faturayı yatır.\n'})
        shown = self.hook('SessionStart', source='startup', start=run_python)
        for wanted in ('TARİHLİ', 'GÖREV', 'BEKLEYEN'):
            self.assertIn(wanted, shown)
        self.assertNotIn('TARİHSİZ', shown)


if __name__ == '__main__':
    unittest.main()
