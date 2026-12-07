"""A follow-up is familiar only to the passage the session actually received."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_continuity as continuity
import beyin_v3_sync as sync_mod
from v3_package_helpers import inherited_env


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
            (vault / 'guide.md').write_text('---\ntitle:\n---\n\n' + self.rollback + '\n', encoding='utf-8')
            (vault / 'deploy.md').write_text('# Deploy\n\n' + self.deployment + '\n', encoding='utf-8')
            self.assertEqual(sync_mod.SyncEngine(vault, state).sync()['status'], 'succeeded')

            hook = ROOT / 'template/.claude/scripts/beyin_v3_hook.py'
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
