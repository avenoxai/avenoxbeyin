"""A follow-up is familiar only to the passage the session actually received."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import unicodedata

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_continuity as continuity
import beyin_v3_sync as sync_mod
from v3_package_helpers import allow_repeats, inherited_env, patient_hook


class ContinuityTopicTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-continuity-topic-')
        self.addCleanup(temporary.cleanup)
        self.vault = Path(temporary.name) / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(Path(temporary.name) / 'state', self.vault)
        self.rollback = 'Quartz rollback switch uses amber profile.'
        self.deployment = 'Copper deployment restart uses indigo protocol.'
        body = ('# Manual\n\n## Rollback\n\n' + self.rollback
                # Whole-source spare-room delivery is valid. Keep this fixture
                # larger than its envelope so it tests an actually unseen section.
                + '\n\n## Background\n\n' + 'Unrelated furniture records. ' * 240
                + '\n\n## Deployment\n\n' + self.deployment + '\n')
        (self.vault / 'guide.md').write_text(body, encoding='utf-8')
        self.store.ingest(dict(id='guide', title='Manual', source='guide.md', text=body))
        query = 'quartz rollback switch'
        context = self.store.context_for('claude', query, strict=True, budget_chars=5000)
        text, delivered = runtime.render_context(context, 5000)
        self.assertIn(self.rollback, text)
        self.assertNotIn(self.deployment, text)
        continuity.remember(self.store, 'claude', 'session', query, delivered, now=100)

    def resolve(self, query, local):
        return continuity.resolve(self.store, 'claude', 'session', query, local,
                                  budget_chars=5000, now=101)

    def test_new_section_words_keep_current_local_evidence(self):
        query = 'copper deployment anlat'
        local = self.store.context_for('claude', query, strict=True, budget_chars=5000)
        self.assertIn(self.deployment, runtime.render_context(local, 5000)[0])
        result, inherited = self.resolve(query, local)
        self.assertFalse(inherited)
        self.assertIs(result, local)
        self.assertIn(self.deployment, runtime.render_context(result, 5000)[0])

    def test_vague_deictic_followup_preserves_delivered_passage(self):
        for query in ('bunu detaylandır', 'şunu kontrol et', 'explain this'):
            with self.subTest(query=query):
                result, inherited = self.resolve(query, runtime.pack_context([]))
                self.assertTrue(inherited)
                text, _ = runtime.render_context(result, 5000)
                self.assertIn(self.rollback, text)
                self.assertNotIn(self.deployment, text)

    def test_pronoun_commands_need_no_word_from_the_old_excerpt(self):
        for query in (unicodedata.normalize('NFD', 'Şuna da bak.'), 'Şuna da bak.', 'Onu da yapar mısın?', 'Bunu biraz daha açar mısın?',
                      'Şimdi bunu tekrar dene', 'bunları da uygula', 'lütfen, onu bir daha anlat',
                      'Onu da kontrol eder misin?', 'Şuna da bir bakabilir misin?'):
            with self.subTest(query=query):
                context, inherited = self.resolve(query, runtime.pack_context([]))
                self.assertTrue(inherited)
                text, _ = runtime.render_context(context, 5000)
                self.assertIn(self.rollback, text)
                self.assertNotIn(self.deployment, text)

    def test_reference_missing_saved_project_is_not_an_unscoped_anchor(self):
        path = continuity._path(self.store, 'claude', 'session')
        marker = json.loads(path.read_text(encoding='utf-8'))
        self.assertIsNone(marker.pop('project'))
        path.write_text(json.dumps(marker), encoding='utf-8')
        local = runtime.pack_context([])
        context, inherited = self.resolve('onu da yap', local)
        self.assertFalse(inherited)
        self.assertIs(context, local)

    def test_plain_commands_do_not_swallow_names_or_other_tasks(self):
        for query in (unicodedata.normalize('NFD', 'Bunu da açar mısın?'), 'bunu aç', 'bunu da', 'onu da kontrol et', 'buna bir bak', 'Şunu detaylandır!'):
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
                fresh = runtime.pack_context([])
                result, inherited = self.resolve(query, fresh)
                self.assertFalse(inherited)
                self.assertIs(result, fresh)

    def test_unanchored_or_changed_source_never_turns_a_pronoun_into_a_search_topic(self):
        from v3_package_helpers import isolated_env, run_python
        with tempfile.TemporaryDirectory(prefix='v3-cont-pronoun-') as tmp:
            root = Path(tmp).resolve()
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            allow_repeats(state)
            env = isolated_env(root / 'home')
            env.update(BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
            target = vault / 'guide.md'
            target.write_text(self.rollback, encoding='utf-8')
            (vault / 'fiber.md').write_text('ONU fiber cihaz ayarı. Onu da yap, bunu aç ve onu kontrol et. FIBERPROOF', encoding='utf-8')
            (vault / 'slides.md').write_text('Sunu aç ve sunu göster komutları. SLIDEPROOF', encoding='utf-8')
            (vault / 'other.md').write_text('Bunu biraz daha açar mısın? Onu da yap. OTHERPROOF', encoding='utf-8')
            for n in range(12):
                (vault / f'other{n}.md').write_text(f'Yeşil bahçe serası ve kargo teslimi {n}.', encoding='utf-8')
            self.assertEqual(sync_mod.SyncEngine(vault, state).sync()['status'], 'succeeded')
            hook = patient_hook(root, ROOT / 'template/.claude/scripts/beyin_v3_hook.py')

            def send(query, turn, session='main'):
                event = dict(hook_event_name='UserPromptSubmit', session_id=session, event_id=turn,
                             cwd=str(vault), prompt=query)
                result = run_python(hook, ['--vault', vault, '--state', state, '--harness', 'claude'],
                                    vault, env, payload=event)
                self.assertEqual(result.returncode, 0)
                self.assertFalse((state / 'hook-error.json').exists())
                return json.loads(result.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

            self.assertIn(self.rollback, send('quartz rollback switch', 'first'))
            self.assertNotIn('PROOF', send('onu da yap', 'outside', 'other'))
            self.assertIn(self.rollback, send('Bunu biraz daha açar mısın?', 'second'))
            for turn, prompt, marker in (('fiber', 'ONU kontrol et', 'FIBERPROOF'),
                                         ('slides', 'Sunu aç', 'SLIDEPROOF')):
                self.assertIn(self.rollback, send('quartz rollback switch', 'anchor-' + turn, turn))
                actual = send(prompt, 'change-' + turn, turn)
                self.assertNotIn(self.rollback, actual)
                self.assertIn(marker, actual)
                follow = send('Onu da yap.', 'follow-' + turn, turn)
                self.assertNotIn(self.rollback, follow)
                self.assertIn(marker, follow)
            target.write_text('Replaced before sync.', encoding='utf-8')
            answer = send('Onu da yap.', 'changed')
            self.assertNotIn(self.rollback, answer)
            self.assertNotIn('PROOF', answer)
            self.assertIn('FIBERPROOF', send('ONU fiber cihaz ayarı', 'topic'))

    def test_ambiguous_or_unverified_change_forgets_the_previous_topic(self):
        def put(name, body):
            (self.vault / (name + '.md')).write_text(body, encoding='utf-8')
            self.store.ingest(dict(id=name, title=name, source=name + '.md', text=body))
            return next(r for r in self.store._records() if r['id'] == name)

        optic = put('optic', 'ONU kontrol et. Kutusu mavi.')
        slides = put('slides', 'Sunu aç. Kapak turuncu.')
        pronoun = put('pronoun', 'Onu kontrol et, şunu aç.')
        compound = put('compound', 'ONU-12 ve Sunu.md için durum.')
        for query, records in (('ONU kontrol et', [pronoun]), ('Sunu aç', [pronoun]),
                               ('ONU kontrol et', [compound]), ('Sunu aç', [compound]),
                               ('ONU kontrol et', [optic, pronoun]), ('Sunu aç', [slides, pronoun]),
                               ('kontrol et', [optic]), ('aç', [slides]),
                               ('yeni iş', [{'id': 'missing-proof', 'text': 'new'}])):
            with self.subTest(query=query, ids=[r['id'] for r in records]):
                guide = self.store.context_for('claude', 'quartz rollback switch', strict=True, budget_chars=5000)
                _, original = runtime.render_context(guide, 5000)
                continuity.remember(self.store, 'claude', 'session', 'quartz rollback switch', original, now=100)
                self.assertTrue(self.resolve('Onu da yap.', runtime.pack_context([]))[1])
                continuity.remember(self.store, 'claude', 'session', query, {'records': records}, now=101)
                fresh = runtime.pack_context([])
                result, inherited = self.resolve('Onu da yap.', fresh)
                self.assertFalse(inherited)
                self.assertIs(result, fresh)

    def test_shouting_generic_commands_does_not_turn_pronouns_into_names(self):
        commands = ('BUNU KONTROL ET', 'ŞUNU AÇ', 'BUNU da yap', 'CHECK THIS',
                    'CHECK THAT', 'APPLY THIS', 'SAME check', 'THEN check')
        body = ' '.join(commands)
        (self.vault / 'quotes.md').write_text(body, encoding='utf-8')
        self.store.ingest(dict(id='quotes', title='Commands', source='quotes.md', text=body))
        row = next(r for r in self.store._records() if r['id'] == 'quotes')
        for i, query in enumerate(commands):
            with self.subTest(query=query):
                session = 'shout-' + str(i)
                continuity.remember(self.store, 'claude', session, query, {'records': [row]}, now=100)
                result = continuity.resolve(self.store, 'claude', session, 'Onu da yap.',
                                            runtime.pack_context([]), budget_chars=5000, now=101)
                self.assertFalse(result[1])

    def test_a_failed_topic_replacement_cannot_silently_restore_the_old_note(self):
        context = self.store.context_for('claude', 'copper deployment restart', strict=True, budget_chars=5000)
        text, delivered = runtime.render_context(context, 5000)
        self.assertIn(self.deployment, text)
        self.assertNotIn(self.rollback, text)
        with patch.object(continuity.os, 'replace', side_effect=OSError('temporary failure')):
            continuity.remember(self.store, 'claude', 'session', 'copper deployment restart', delivered, now=101)
        self.assertFalse(self.resolve('Onu da yap.', runtime.pack_context([]))[1])

    def test_failed_replacement_keeps_a_newer_successful_turn(self):
        def rendered(query):
            context = self.store.context_for('claude', query, strict=True, budget_chars=5000)
            return runtime.render_context(context, 5000)[1]

        early = rendered('quartz rollback switch')
        latest = rendered('copper deployment restart')
        replace = os.replace

        def write_newer_then_fail(*args):
            with patch.object(continuity.os, 'replace', replace):
                continuity.remember(self.store, 'claude', 'session', 'copper deployment restart', latest, now=101)
            raise OSError('earlier write failed')

        with patch.object(continuity.os, 'replace', side_effect=write_newer_then_fail):
            continuity.remember(self.store, 'claude', 'session', 'quartz rollback switch', early, now=100)
        result, inherited = self.resolve('Onu da yap.', runtime.pack_context([]))
        self.assertTrue(inherited)
        text, _ = runtime.render_context(result, 5000)
        self.assertIn(self.deployment, text)
        self.assertNotIn(self.rollback, text)

    def test_only_the_delivered_text_can_confirm_a_literal_topic(self):
        body = 'Onu kontrol et.\n\n' + 'Ara not. ' * 700 + '\n\nONU cihazı.'
        (self.vault / 'cable.md').write_text(body, encoding='utf-8')
        self.store.ingest(dict(id='cable', title='ONU', source='cable.md', text=body))
        cable = next(r for r in self.store._records() if r['id'] == 'cable')
        partial = dict(cable, text='Onu kontrol et.', text_truncated=True)
        continuity.remember(self.store, 'claude', 'session', 'ONU kontrol et',
                            {'records': [partial]}, now=101)
        self.assertFalse(self.resolve('Şuna da bak.', runtime.pack_context([]))[1])

    def test_folder_change_blocks_scoped_inheritance_but_not_shared_notes(self):
        from v3_package_helpers import isolated_env, run_python
        with tempfile.TemporaryDirectory(prefix='v3-cont-cwd-') as tmp:
            root = Path(tmp).resolve()
            vault, state = root / 'vault', root / 'state'
            env = isolated_env(root / 'home')
            env.update(BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
            allow_repeats(state)
            for name in ('garden', 'harbor'):
                (vault / 'Projects' / name).mkdir(parents=True)
            mapping = {'folders': {'Projects/garden': 'garden', 'Projects/harbor': 'harbor'}}
            (vault / '.beyin-projects.json').write_text(json.dumps(mapping), encoding='utf-8')
            (vault / 'Projects/garden/design.md').write_text(
                '---\nid: sector\nproject: garden\n---\nOrchid terrace design. GARDENPROOF', encoding='utf-8')
            (vault / 'Projects/garden/mapped.md').write_text('Ginkgo bronze butterfly. MAPPEDPROOF', encoding='utf-8')
            (vault / 'guide.md').write_text('Winter plum calendar. GLOBALPROOF', encoding='utf-8')
            self.assertEqual(sync_mod.SyncEngine(vault, state).sync()['status'], 'succeeded')

            script = patient_hook(root, ROOT / 'template/.claude/scripts/beyin_v3_hook.py')

            def ask(session, folder, prompt, project=None):
                event = dict(hook_event_name='UserPromptSubmit', session_id=session,
                             event_id=session + prompt, prompt=prompt, project=project,
                             cwd=str(vault / 'Projects' / folder))
                result = run_python(script, ['--vault', vault, '--state', state, '--harness', 'codex'],
                                    vault, env, payload=event)
                self.assertEqual(result.returncode, 0)
                self.assertFalse((state / 'hook-error.json').exists())
                return json.loads(result.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

            for session, folder, explicit, keep in (('same', 'garden', None, True), ('new', 'harbor', None, False),
                                                     ('override', 'harbor', 'garden', True)):
                self.assertIn('GARDENPROOF', ask(session, 'garden', 'Orchid terrace design'))
                self.assertEqual('GARDENPROOF' in ask(session, folder, 'Şuna da bak.', explicit), keep)
            for session, folder, keep in (('mapped', 'garden', True), ('switch', 'harbor', False)):
                self.assertIn('MAPPEDPROOF', ask(session, 'garden', 'Ginkgo bronze butterfly'))
                self.assertEqual('MAPPEDPROOF' in ask(session, folder, 'Şuna da bak.'), keep)
            self.assertIn('GLOBALPROOF', ask('common', 'garden', 'Winter plum calendar'))
            self.assertIn('GLOBALPROOF', ask('common', 'harbor', 'Bunu da yap.'))

    def test_concrete_words_in_delivered_passage_still_allow_followup(self):
        result, inherited = self.resolve('amber switch anlat', runtime.pack_context([]))
        self.assertTrue(inherited)
        text, _ = runtime.render_context(result, 5000)
        self.assertIn(self.rollback, text)
        self.assertNotIn(self.deployment, text)

    def test_non_string_frontmatter_title_keeps_continuity_working(self):
        cases = [
            ('empty-yaml-title', '---\ntitle:\n---\n\n', None),
            ('numeric-yaml-title', '---\ntitle: 2026\n---\n\n', 2026),
            ('json-null-title', '---\n{"title": null}\n---\n\n', None),
            ('zero-yaml-title', '---\ntitle: 0\n---\n\n', 0),
            ('zero-json-title', '---\n{"title": 0.0}\n---\n\n', 0.0),
            ('false-yaml-title', '---\ntitle: false\n---\n\n', False),
        ]
        for label, header, expected_title in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory(prefix='v3-cont-title-') as tmp:
                vault = Path(tmp) / 'vault'
                state = Path(tmp) / 'state'
                vault.mkdir()
                (vault / 'guide.md').write_text(header + self.rollback + '\n', encoding='utf-8')
                (vault / 'deploy.md').write_text('# Deploy\n\n' + self.deployment + '\n', encoding='utf-8')
                engine = sync_mod.SyncEngine(vault, state)
                synced = engine.sync()
                self.assertEqual(synced['status'], 'succeeded')
                self.assertEqual(synced['warnings'], [])
                stored = next(r for r in engine.store._records() if r['source'] == 'guide.md')
                self.assertEqual(stored['title'], expected_title)

                query = 'quartz rollback switch'
                context = engine.store.context_for('claude', query, strict=True, budget_chars=5000)
                _, delivered = runtime.render_context(context, 5000)
                continuity.remember(engine.store, 'claude', 'session', query, delivered, now=100)

                result, inherited = continuity.resolve(
                    engine.store, 'claude', 'session', 'bunu detaylandır',
                    runtime.pack_context([]), budget_chars=5000, now=101)
                self.assertTrue(inherited)
                self.assertIn(self.rollback, runtime.render_context(result, 5000)[0])

                local = engine.store.context_for('claude', 'copper deployment anlat', strict=True, budget_chars=5000)
                switched, inherited_switch = continuity.resolve(
                    engine.store, 'claude', 'session', 'copper deployment anlat',
                    local, budget_chars=5000, now=102)
                self.assertFalse(inherited_switch)
                self.assertIs(switched, local)

                if expected_title is None:
                    # None must not stringify to "None" and make "none" look familiar.
                    empty = runtime.pack_context([])
                    none_res, none_inherited = continuity.resolve(
                        engine.store, 'claude', 'session', 'none anlat',
                        empty, budget_chars=5000, now=103)
                    self.assertFalse(none_inherited)
                    self.assertIs(none_res, empty)
                else:
                    title_res, title_inherited = continuity.resolve(
                        engine.store, 'claude', 'session', f'{expected_title} detaylandır',
                        runtime.pack_context([]), budget_chars=5000, now=103)
                    self.assertTrue(title_inherited)
                    self.assertIn(self.rollback, runtime.render_context(title_res, 5000)[0])

    def test_hook_followup_does_not_crash_when_anchored_note_has_empty_yaml_title(self):
        with tempfile.TemporaryDirectory(prefix='v3-cont-hook-') as tmp:
            root = Path(tmp)
            vault = root / 'vault'
            state = root / 'state'
            home = root / 'home'
            vault.mkdir()
            home.mkdir()
            allow_repeats(state)
            (vault / 'guide.md').write_text('---\ntitle:\n---\n\n' + self.rollback + '\n', encoding='utf-8')
            (vault / 'deploy.md').write_text('# Deploy\n\n' + self.deployment + '\n', encoding='utf-8')
            self.assertEqual(sync_mod.SyncEngine(vault, state).sync()['status'], 'succeeded')

            hook = patient_hook(root, ROOT / 'template/.claude/scripts/beyin_v3_hook.py')
            cmd = [sys.executable, str(hook), '--vault', str(vault), '--state', str(state),
                   '--harness', 'claude', '--event', 'UserPromptSubmit']
            env = inherited_env(HOME=str(home), USERPROFILE=str(home))

            def submit(prompt):
                return subprocess.run(
                    cmd,
                    input=json.dumps({'session_id': 'sess-title-none', 'prompt': prompt}),
                    text=True, encoding='utf-8', capture_output=True, env=env, check=False,
                )

            turn1 = submit('quartz rollback switch')
            self.assertEqual(turn1.returncode, 0, turn1.stderr)
            self.assertIn(self.rollback, turn1.stdout)
            self.assertFalse((state / 'hook-error.json').exists())

            turn2 = submit('bunu detaylandır')
            self.assertEqual(turn2.returncode, 0, turn2.stderr)
            self.assertIn(self.rollback, turn2.stdout)
            self.assertNotIn('V3 source sync failed or conflicted', turn2.stdout)
            self.assertFalse((state / 'hook-error.json').exists())

            turn3 = submit('copper deployment anlat')
            self.assertEqual(turn3.returncode, 0, turn3.stderr)
            self.assertIn(self.deployment, turn3.stdout)
            self.assertNotIn('V3 source sync failed or conflicted', turn3.stdout)
            self.assertFalse((state / 'hook-error.json').exists())


if __name__ == '__main__':
    unittest.main()
