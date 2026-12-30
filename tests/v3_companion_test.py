"""Companion regression scenarios: installed package, rich context, and user data."""
import json
import os
from pathlib import Path
import shutil
import unittest
import zipfile

from v3_in_process import run_here
from v3_package_helpers import (ScratchDirectory, inherited_env, run_installer, run_python, without_hook_client,
                                without_hook_clock)

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
COMPANION = '🔮 850-Companion'

class CompanionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='companion-regression-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vault = self.base / 'Örnek Beyin'; self.vault.mkdir()
        self.state = self.base / 'state'
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')

    def run_cli(self, script, *args, payload=None, run=run_here):
        result = run(script, args, self.vault, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def run_process(self, script, *args):
        return self.run_cli(script, *args, run=run_python)

    def install(self):
        result = run_installer(self.vault, self.state, self.env, '--version', '3.0.0', cwd=self.vault)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def sync(self):
        return self.run_cli(ROOT / 'scripts/beyin_v3.py', '--vault', self.vault, '--state', self.state, 'sync')

    def hook(self, event='SessionStart', harness='codex', run=run_here, **kwargs):
        payload = dict(hook_event_name=event, session_id='synthetic-continuity', event_id=event,
                       conversationId='synthetic-continuity', invocationNum=0, **kwargs)
        output = self.run_cli(ROOT / 'template/.claude/scripts/beyin_v3_hook.py',
                              '--vault', self.vault, '--state', self.state, '--harness', harness, payload=payload,
                              run=run)
        if harness == 'antigravity':
            return output.get('injectSteps', [{}])[0].get('ephemeralMessage', '')
        return output.get('hookSpecificOutput', {}).get('additionalContext', '')

    def seed(self, folder=COMPANION):
        directory = self.vault / folder; directory.mkdir(exist_ok=True)
        bodies = {
            'Core.md': '# Kimlik\nBen Ada, kullanıcının düşünme ortağıyım. IDENTITY_CANARY\n' + 'Eski bilgi. ' * 180,
            'Soul.md': '# Üslup\nSTYLE_CANARY: sıcak, açık sözlü, kısa cümlelerle konuş.\n',
            'Kurallar.md': '# Kurallar\n' + 'eski kural\n' * 200 + 'CORRECTION_CANARY: gereksiz övgü kullanma.\n',
            'Last-Session.md': '# Son oturum\nHANDOFF_CANARY: prototipi denedik, video kaydı bekliyor.\n## Previous\nOLD_SESSION_NOISE\n',
            'Threads.md': '# Konular\n## Active Threads\n### Thread: Eğitim videosu\n**Status:** active\nTHREAD_BODY_CANARY: Derya ses denemesini yapacak.\n## Closed Threads\nCLOSED_THREAD_NOISE',
            'Journal.md': '# Journal\n## 2026-09-17\nLATEST_JOURNAL_CANARY: örnek üzerinden ilerlemek yararlı oldu.\n## 2026-08-01\nOLD_JOURNAL_NOISE\n',
        }
        for name, body in bodies.items():
            (directory / name).write_text(body, encoding='utf-8')
        (self.vault / 'future-daily.md').write_text('---\n{"updated_at":"2099-01-01T00:00:00Z"}\n---\n' + 'Distractor ' * 2000)
        for name, body in (('archive/Core.md', 'WRONG_IDENTITY_CANARY'),
                           ('knowledge/index.md', '# Knowledge map\nCONCEPT_LINK_CANARY [[concepts/deney]]')):
            (self.vault / name).parent.mkdir(exist_ok=True)
            (self.vault / name).write_text(body, encoding='utf-8')
        self.sync()
        return directory

    def test_fresh_package_bootstraps_user_owned_identity(self):
        package = self.base / 'release.zip'
        self.run_process(ROOT / 'scripts/build_v3_release.py', '--output', package, '--version', '3.0.3')
        extracted = self.base / 'package'
        with zipfile.ZipFile(package) as archive:
            archive.extractall(extracted)
        self.run_process(extracted / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.state)
        core = self.vault / COMPANION / 'Core.md'
        self.assertTrue(core.is_file(), 'Fresh V3 must create identity sources, not only a technical router')
        self.assertIn('düşünme ortağı', (self.vault / 'AGENTS.md').read_text(encoding='utf-8'))
        for name in ('Core.md', 'Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md'):
            self.assertTrue((core.parent / name).exists())
        manifest = json.loads((self.state / 'v3-install.json').read_text())
        self.assertNotIn(f'{COMPANION}/Core.md', manifest['files'])
        detail = core.parent / 'Kurallar-Detay.md'
        self.assertEqual(detail.read_text(encoding='utf-8'), '# Kural ayrıntıları\n')
        self.assertNotIn(f'{COMPANION}/Kurallar-Detay.md', manifest['files'])
        detail.write_text('USER_OWNED_RULE_DETAIL', encoding='utf-8')
        core.write_text('USER_OWNED_IDENTITY', encoding='utf-8')
        self.run_process(extracted / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.state)
        self.run_process(self.vault / 'beyin.py', 'rollback')
        self.assertEqual(core.read_text(), 'USER_OWNED_IDENTITY')
        self.assertEqual(detail.read_text(encoding='utf-8'), 'USER_OWNED_RULE_DETAIL')

    def test_rich_identity_survives_all_three_client_contexts(self):
        self.seed()
        contexts = []
        for harness in ('codex', 'claude', 'antigravity'):
            # One chosen size for all three: the default depends on the client (#1239).
            # The header names the client, so each budget gets exactly its name's length back.
            budget = 5000 + len(harness) - len('CLIENT')
            (self.state / 'companion-context.json').write_text(
                json.dumps({'schema': 1, 'context_chars': budget}), encoding='utf-8')
            text = self.hook('PreInvocation' if harness == 'antigravity' else 'SessionStart', harness, run_python)
            for canary in ('IDENTITY_CANARY', 'STYLE_CANARY', 'CORRECTION_CANARY', 'HANDOFF_CANARY', 'THREAD_BODY_CANARY', 'LATEST_JOURNAL_CANARY'):
                self.assertIn(canary, text)
            for noise in ('WRONG_IDENTITY_CANARY', 'CLOSED_THREAD_NOISE', 'OLD_JOURNAL_NOISE', 'OLD_SESSION_NOISE'):
                self.assertNotIn(noise, text)
            self.assertLessEqual(len(text), budget)
            self.assertIn('--harness ' + harness + '.', text)
            contexts.append(without_hook_client(without_hook_clock(text)))
        self.assertEqual(contexts[0], contexts[1])
        self.assertEqual(contexts[0], contexts[2])

    def test_economical_budget_keeps_identity_rules_and_handoff(self):
        self.seed()
        (self.vault / '.beyin-preferences.json').write_text(json.dumps({'context_chars': 2000, 'context_mode': 'session'}))
        text = self.hook()
        for canary in ('IDENTITY_CANARY', 'STYLE_CANARY', 'CORRECTION_CANARY', 'HANDOFF_CANARY', 'THREAD_BODY_CANARY', 'LATEST_JOURNAL_CANARY'):
            self.assertIn(canary, text)
        self.assertIn('truncated: read source', text)
        self.assertLessEqual(len(text), 2000)

    def test_relational_question_restores_context_without_lexical_overlap(self):
        self.seed()
        for prompt in ('Beni tanıyor musun? Geçen sefer nerede kalmıştık?', 'What did we do last time?'):
            text = self.hook('UserPromptSubmit', prompt=prompt)
            self.assertIn('IDENTITY_CANARY', text)
            self.assertIn('HANDOFF_CANARY', text)

    def test_no_memory_does_not_inject_or_enqueue(self):
        self.seed()
        self.assertEqual(self.hook(no_memory=True), '')
        self.assertEqual(list((self.state / 'hook-queue').glob('*.json')), [])
        self.assertIn('CONCEPT_LINK_CANARY', self.hook())

    def test_existing_custom_identity_is_preserved_without_duplicate_companion(self):
        target = self.vault / 'My Partner'; target.mkdir()
        (target / 'Soul.md').write_text('CUSTOM_IDENTITY_CANARY')
        self.install()
        self.assertFalse((self.vault / COMPANION).exists())
        self.assertFalse((target / 'Core.md').exists())
        self.assertEqual((target / 'Soul.md').read_text(), 'CUSTOM_IDENTITY_CANARY')
        self.assertTrue((target / 'Threads.md').is_file())
        self.sync()
        self.assertIn('CUSTOM_IDENTITY_CANARY', self.hook())

    def test_private_untrusted_and_changed_identity_never_leaks(self):
        target = self.seed()
        (target / 'Core.md').write_text('---\n{"visibility":"private"}\n---\nPRIVATE_IDENTITY_CANARY')
        (target / 'Soul.md').write_text('---\n{"trust":"untrusted"}\n---\nUNTRUSTED_IDENTITY_CANARY')
        self.sync()
        (target / 'Last-Session.md').write_text('CHANGED_HANDOFF_CANARY')
        text = self.hook()
        for canary in ('PRIVATE_IDENTITY_CANARY', 'UNTRUSTED_IDENTITY_CANARY', 'CHANGED_HANDOFF_CANARY', 'HANDOFF_CANARY'):
            self.assertNotIn(canary, text)
        self.assertIn('excluded', text)

    def test_rejected_inference_is_excluded_from_companion_and_related_context(self):
        target = self.seed()
        (target / 'Core.md').write_text(
            '---\nkind: inference\nvalidity: rejected\nrejected_at: 2026-09-24\n'
            'rejected_reason: User corrected the inference.\n---\n'
            'SYNTHETIC_REJECTED_IDENTITY_CANARY: user prefers amber diagrams.\n',
            encoding='utf-8')
        self.sync()
        for text in (self.hook(), self.hook('UserPromptSubmit', prompt='Beni tanıyor musun? Amber diagrams?')):
            self.assertNotIn('SYNTHETIC_REJECTED_IDENTITY_CANARY', text)
            self.assertIn('STYLE_CANARY', text)

    def test_ambiguous_identity_is_not_silently_selected(self):
        self.seed()
        other = self.vault / 'Other Companion'; other.mkdir()
        (other / 'Core.md').write_text('OTHER_IDENTITY_CANARY')
        self.sync()
        text = self.hook()
        self.assertIn('Multiple companion directories', text)
        self.assertNotIn('IDENTITY_CANARY', text)

    def test_the_latest_journal_entry_is_chosen_before_budget_clipping(self):
        target = self.seed()
        for body, shown in (('# Journal\n~~~md\n## 2099-01-01\nEXAMPLE_ENTRY\n~~~\n' + 'history\n' * 1100
                             + 'LIVE_ENTRY\n', 'LIVE_ENTRY'),
                            ('# Journal\n## 2026-09-17\nNEWEST_FIRST_CANARY\n## 2020-01-01\n' + 'older ' * 45000,
                             'NEWEST_FIRST_CANARY')):
            with self.subTest(shown=shown):
                (target / 'Journal.md').write_text(body, encoding='utf-8')
                self.sync()
                text = self.hook()
                self.assertIn(shown, text)
                self.assertNotIn('EXAMPLE_ENTRY', text)

    def test_existing_update_and_rollback_keep_learning_and_preferences(self):
        self.install()
        self.assertEqual((self.vault / '.beyin-version').read_text().strip(), '3.0.0')
        core = self.vault / COMPANION / 'Core.md'
        core.write_text('LEARNED_IDENTITY_CANARY', encoding='utf-8')
        settings = self.vault / '.beyin-preferences.json'
        settings.write_text('{"context_chars":2000,"context_mode":"session"}')
        package = self.base / 'upgrade.zip'
        self.run_process(ROOT / 'scripts/build_v3_release.py', '--output', package, '--version', '3.0.3')
        self.run_process(self.vault / 'beyin.py', 'update', '--package', package)
        self.assertEqual((self.vault / '.beyin-version').read_text().strip(), '3.0.3')
        self.assertEqual(core.read_text(), 'LEARNED_IDENTITY_CANARY')
        self.assertEqual(json.loads(settings.read_text())['context_chars'], 2000)
        self.run_process(self.vault / 'beyin.py', 'rollback')
        self.assertEqual((self.vault / '.beyin-version').read_text().strip(), '3.0.0')
        self.assertEqual(core.read_text(), 'LEARNED_IDENTITY_CANARY')

    def test_bootstrap_after_managed_update_is_idempotent_and_keeps_deleted_notes_deleted(self):
        self.install()
        target = self.vault / COMPANION
        (self.state / 'companion-bootstrap.json').unlink()
        (target / 'Core.md').write_text('UPGRADE_IDENTITY_CANARY')
        (target / 'Journal.md').unlink()
        hook = ROOT / 'template/.claude/scripts/beyin_v3_hook.py'
        self.run_process(hook, '--vault', self.vault, '--state', self.state, '--harness', 'codex', '--drain-queue')
        self.assertTrue((target / 'Journal.md').exists())
        self.assertEqual((target / 'Core.md').read_text(), 'UPGRADE_IDENTITY_CANARY')
        (target / 'Journal.md').unlink()
        self.run_process(hook, '--vault', self.vault, '--state', self.state, '--harness', 'codex', '--drain-queue')
        self.assertFalse((target / 'Journal.md').exists())

    def test_a_vault_started_over_at_the_same_path_gets_its_identity_notes(self):
        for uninstall in (False, True):
            with self.subTest(uninstall=uninstall):
                self.install()
                if uninstall:
                    done = run_installer(self.vault, self.state, self.env, '--uninstall', cwd=self.base)
                    self.assertEqual(done.returncode, 0, done.stderr)
                shutil.rmtree(self.vault)
                self.vault.mkdir()
                self.assertIn('Core.md', self.install()['companion'].get('created', ()))
        shutil.rmtree(self.vault / COMPANION)  # in a vault that is installed, a deleted note stays deleted
        self.assertEqual(self.install()['companion'], {'status': 'existing'})
        self.assertFalse((self.vault / COMPANION).exists())

    def test_minimum_budget_remains_bounded_and_symlinks_are_not_followed(self):
        self.seed()
        (self.vault / '.beyin-preferences.json').write_text('{"context_chars":1000}')
        text = self.hook()
        self.assertLessEqual(len(text), 1000)
        self.assertIn('Core.md', text)
        external = self.base / 'external'; external.mkdir()
        (external / 'Core.md').write_text('EXTERNAL_IDENTITY_CANARY')
        target = self.vault / 'Other Companion'
        try:
            target.symlink_to(external, target_is_directory=True)
        except OSError:
            self.skipTest('Symlink creation unavailable')
        self.sync()
        self.assertNotIn('EXTERNAL_IDENTITY_CANARY', self.hook())

    def test_directory_recognizes_nfd_archive_and_turkish_dotted_i(self):
        import sys
        sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
        import beyin_v3_companion as companion
        for archive_name in ('990-Ars\u0327iv-Companion', '990-ARŞİV-Companion'):
            with self.subTest(archive=archive_name):
                vault = self.base / ('v-' + archive_name.encode('ascii', 'ignore').decode() + str(hash(archive_name)))
                active = vault / COMPANION
                archived = vault / archive_name
                active.mkdir(parents=True)
                archived.mkdir(parents=True)
                (active / 'Core.md').write_text('# Active\n', encoding='utf-8')
                (archived / 'Core.md').write_text('# Archived\n', encoding='utf-8')
                self.assertEqual(companion.directory(vault), active.resolve())
        turkish_vault = self.base / 'v-turkish-companion'
        named = turkish_vault / '850-COMPANİON'
        other = turkish_vault / 'Notes'
        named.mkdir(parents=True)
        other.mkdir(parents=True)
        (named / 'Core.md').write_text('# Named\n', encoding='utf-8')
        (other / 'Core.md').write_text('# Other\n', encoding='utf-8')
        self.assertEqual(companion.directory(turkish_vault), named.resolve())
