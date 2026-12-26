"""Read-only doctor diagnosis of project-rule matching and budgets, compared with what the hook delivers (#1489)."""
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, patient_hook, run_python, snapshot

CLI = ROOT / 'scripts/beyin_v3.py'
SCRIPTS = str(ROOT / 'template/.claude/scripts')
ATLAS = '# Atlas\n- Atlas kuralı.\n'
TRIGGERED = '---\n{"tetikler": ["Atlas"]}\n---\n' + ATLAS


class DoctorProjectRuleQueryTest(unittest.TestCase):
    run_script = staticmethod(run_here)  # one test below starts the same scripts as real processes

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-doctor-proj-query-')
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.vault = base / 'vault'
        self.vault.mkdir()
        self.state = base / 'state'
        self.env = isolated_env(base / 'home')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        self.hook = patient_hook(base, self.vault / '.claude/scripts/beyin_v3_hook.py')

    def _output(self, script, args, cwd=None, payload=None):
        done = self.run_script(script, args, cwd or self.vault, self.env, payload)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return done.stdout.decode('utf-8')

    def _cli(self, *args, cwd=None, state=None):
        return self._output(CLI, ['--vault', self.vault, '--state', state or self.state, '--json', *args], cwd)

    def _human(self, *args, cwd=None):
        return self._output(self.vault / 'beyin.py', ['doctor', '--human', *args], cwd)

    def _diagnose(self, query, harness='codex', cwd=None):
        return json.loads(self._cli('doctor', '--harness', harness, '--query', query, cwd=cwd))[
            'project_rule_diagnosis']

    def _hook_text(self, event, query, harness, cwd):
        """The context the installed hook really delivers for this event."""
        payload = {'hook_event_name': event, 'session_id': f'parity-{event}', 'cwd': str(cwd)}
        if event == 'UserPromptSubmit' or harness in ('hermes', 'opencode'):
            payload['prompt'] = query
        output = json.loads(self._output(
            self.hook, ['--vault', self.vault, '--state', self.state, '--harness', harness], cwd, payload))
        text = output.get('hookSpecificOutput', {}).get('additionalContext', '')
        # A failed hook must not pass as "no rule": an opening always carries the receipt line, and a
        # prompt gets {} (nothing for it), its project rules, or retrieved context with that line.
        if event == 'SessionStart' or output and not text.startswith('Project rules ['):
            self.assertIn('Receipt session=', text)
        return text

    def _assert_matches_hook(self, query, harness='codex', cwd=None):
        """The diagnosis names exactly the project rules the real hook delivers."""
        cwd = cwd or self.vault
        diag = self._diagnose(query, harness, cwd)
        for key, event in (('opening', 'SessionStart'), ('turn', 'UserPromptSubmit')):
            claimed = {diag[key]['project']} if diag[key]['status'] == 'matched' else set()
            text = self._hook_text(event, query, harness, cwd)
            delivered = {path.name for path in (self.vault / 'projects').iterdir()
                         if f'[projects/{path.name}/Kurallar.md]\n' in text}
            self.assertEqual(claimed, delivered, (key, harness, query))
        return diag

    def _seed_project(self, name, body):
        """Write and index one project's rules; returns its folder."""
        folder = self.vault / 'projects' / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'Kurallar.md').write_text(body, encoding='utf-8', newline='\n')  # one length on Windows too
        self._cli('sync')
        return folder

    def test_harness_without_query_errors(self):
        done = self.run_script(CLI, ['--vault', self.vault, '--state', self.state, '--json', 'doctor',
                                     '--harness', 'codex'], self.vault, self.env)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(b'--query', done.stderr)

    def test_project_without_tetikler_is_not_loaded_from_the_vault_root(self):
        self._seed_project('Atlas', ATLAS)
        for harness in ('codex', 'claude'):
            diag = self._assert_matches_hook('Atlas geliştirme', harness)
            self.assertEqual(diag['measurement'], 'reference_only')
            self.assertEqual(diag['harness'], harness)
            self.assertIsNone(diag['active_project'])
            self.assertEqual(diag['opening'], {'status': 'no_active_project', 'project': None})
            self.assertEqual(diag['turn']['status'], 'not_triggered')
            self.assertIsNone(diag['turn']['project'])
        diag = self._assert_matches_hook('tamamen alakasiz soru', 'claude')
        self.assertEqual(diag['opening']['status'], 'no_active_project')
        self.assertEqual(diag['turn']['status'], 'no_match')
        self.assertIsNone(diag['turn']['project'])

    def test_opening_follows_the_working_directory(self):
        folder = self._seed_project('Atlas', ATLAS)
        for harness in ('codex', 'claude'):
            diag = self._assert_matches_hook('tamamen alakasiz soru', harness, folder)
            self.assertEqual(diag['active_project'], 'Atlas')
            self.assertEqual(diag['opening']['matched_via'], 'folder')
            self.assertEqual(diag['opening']['rule_status'], 'fits')
            self.assertEqual(diag['turn']['status'], 'no_match')

    def test_continuity_question_uses_the_opening_path(self):
        self._seed_project('Atlas', ATLAS)
        beta = self._seed_project('Beta', '# Beta\n- Beta kuralı.\n')
        for harness in ('codex', 'claude'):
            diag = self._assert_matches_hook('Atlas nerede kaldık?', harness)
            self.assertEqual(diag['turn']['project'], 'Atlas')
            self.assertEqual(diag['turn']['path'], 'opening')
            self.assertEqual(diag['turn']['rule_status'], 'fits')
            self.assertEqual(diag['turn_budget'], diag['opening_budget'])
        # On this path the working directory wins over the project the question names.
        self.assertEqual(self._assert_matches_hook('Atlas nerede kaldık?', cwd=beta)['turn']['project'], 'Beta')

    def test_another_active_project_drops_the_trigger(self):
        folder = self._seed_project('Atlas', TRIGGERED)
        self._seed_project('Beta', TRIGGERED.replace('Atlas', 'Beta'))
        for harness in ('codex', 'claude'):
            diag = self._assert_matches_hook('Beta geliştirme', harness, folder)
            self.assertEqual(diag['opening']['project'], 'Atlas')
            self.assertEqual(diag['turn']['status'], 'other_active_project')
            self.assertEqual(diag['turn']['triggered_project'], 'Beta')
        self.assertEqual(self._assert_matches_hook('Atlas geliştirme', cwd=folder)['turn']['project'], 'Atlas')
        self.assertIn('Beta tetiklendi, ancak çalışma klasörü Atlas',
                      self._human('--query', 'Beta geliştirme', cwd=folder))

    def test_clients_that_open_with_the_first_prompt(self):
        self._seed_project('Atlas', ATLAS)
        for harness in ('hermes', 'opencode'):
            diag = self._assert_matches_hook('Atlas geliştirme', harness)
            self.assertEqual(diag['opening']['project'], 'Atlas')
            self.assertEqual(diag['opening']['matched_via'], 'name')

    def test_project_rules_still_open_with_the_companion_off(self):
        folder = self._seed_project('Atlas', ATLAS)
        (self.vault / '.beyin-parts.json').write_text(
            json.dumps({'version': 1, 'parts': {'seed/companion': 'off'}}), encoding='utf-8')
        diag = self._assert_matches_hook('Atlas nerede kaldık?', cwd=folder)
        for key in ('opening', 'turn'):
            self.assertEqual(diag[key]['project'], 'Atlas')
            self.assertEqual(diag[key]['rule_status'], 'fits')

    def test_project_with_tetikler_matches_in_turn(self):
        self.run_script = run_python  # the commands and both hook events as real processes
        self._seed_project('Atlas', '---\n{"tetikler": ["Atlas", "gelistirme", "füzyon"]}\n---\n' + ATLAS)
        for query, matched_via in (('Atlas geliştirme', 'name_and_trigger'), ('Füzyon planı', 'trigger')):
            diag = self._assert_matches_hook(query)
            self.assertEqual(diag['opening']['status'], 'no_active_project')
            self.assertEqual(diag['turn']['status'], 'matched')
            self.assertEqual(diag['turn']['path'], 'trigger')
            self.assertEqual(diag['turn']['matched_via'], matched_via)
            self.assertEqual(diag['turn']['project'], 'Atlas')
            self.assertEqual(diag['turn']['rule_status'], 'fits')

    def test_ambiguous_projects_and_turn_trigger_interaction(self):
        self._seed_project('Atlas', ATLAS)
        self._seed_project('Beta', '# Beta\n- Beta kuralı.\n')
        self.assertEqual(self._assert_matches_hook('Atlas ve Beta')['turn']['status'], 'not_triggered')
        turn = self._assert_matches_hook('Atlas ve Beta nerede kaldık?')['turn']
        self.assertEqual((turn['status'], turn['conflict_count']), ('ambiguous', 2))
        # Once one project adds tetikler, both projects still match the query: ambiguous in the turn too.
        self._seed_project('Atlas', TRIGGERED)
        turn = self._assert_matches_hook('Atlas ve Beta')['turn']
        self.assertEqual((turn['status'], turn['conflict_count']), ('ambiguous', 2))

    def test_failed_diagnosis_keeps_the_completed_opening_results(self):
        self._seed_project('Atlas', ATLAS)
        plain = json.loads(self._cli('doctor'))
        self.assertNotIn('project_rule_diagnosis', plain, 'no query, no diagnosis')

        def broken(*args, **kwargs):
            raise RuntimeError('SECRET_DETAIL')

        def break_diagnosis():
            sys.path.insert(0, SCRIPTS)
            import beyin_v3_companion
            sys.path.remove(SCRIPTS)
            beyin_v3_companion.diagnose_project_rule_query = broken

        done = run_here(CLI, ['--vault', self.vault, '--state', self.state, '--json', 'doctor', '--query', 'Atlas'],
                        self.vault, self.env, prepare=break_diagnosis)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(b'SECRET_DETAIL', done.stdout)
        data = json.loads(done.stdout)
        self.assertEqual(data['project_rule_diagnosis'], {
            'status': 'unavailable', 'error': 'RuntimeError', 'harness': 'claude', 'measurement': 'reference_only'})
        self.assertNotEqual(plain['companion_rules_opening']['status'], 'unavailable')
        for key in ('companion_rules_opening', 'companion_opening'):
            self.assertEqual(data[key], plain[key])

    def test_before_the_first_sync_the_opening_is_not_synced_instead_of_an_error(self):
        state = Path(self.tmp.name) / 'fresh-state'
        for existing in (False, True):  # no index file, and one that was never initialized
            if existing:
                state.mkdir()
                (state / 'memory.sqlite3').touch()
            data = json.loads(self._cli('doctor', '--query', 'Atlas', state=state))
            for key in ('companion_rules_opening', 'companion_opening'):
                self.assertEqual(data[key], {'status': 'not_synced'})
            self.assertEqual(data['project_rule_diagnosis'], {
                'status': 'not_synced', 'harness': 'claude', 'measurement': 'reference_only'})
        spec = importlib.util.spec_from_file_location('v3_not_synced_entry', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        line, = entry.project_rule_diagnosis_lines(data['project_rule_diagnosis'])
        self.assertIn('beyin.py sync', line)

    def test_clipping_detected_in_turn_and_tight_opening(self):
        folder = self._seed_project('Atlas', TRIGGERED + ''.join(
            f'- Atlas kural satırı numara {i}: tüm belgelerde tutarlı biçimi koru ve eksik bırakma.\n'
            for i in range(1, 50)))
        # A tight budget clips both the opening and a normal turn (2000 // 3 = 666).
        self._cli('preferences', '--context-chars', '2000')
        diag = self._assert_matches_hook('Atlas', cwd=folder)
        for key in ('opening', 'turn'):
            self.assertEqual((diag[key]['status'], diag[key]['rule_status']), ('matched', 'clipped'))
            self.assertIs(diag[key]['clipped'], True)
        self.assertLess(diag['turn']['share'], diag['turn']['chars'])

    def test_budget_measurement_follows_the_hook_at_each_limit(self):
        folder = self.vault / 'projects/Atlas'
        plain, turkish = '- Sade kural burada durur.\n', '- şğüöçı İĞÜŞÖÇ ğüşöçı.\n'
        # (client, context_chars, opening chars, rule line, rule length, opening, turn)
        cases = (('claude', 4000, 0, plain, 2000, 'fits', 'clipped'),  # a prompt gives rules a third
                 ('claude', 12000, 0, plain, 3500, 'fits', 'clipped'),  # of what the client shows
                 ('claude', 12000, 3000, plain, 2900, 'clipped', 'fits'),  # a separate opening budget
                 ('codex', 12000, 0, turkish, 6500, 'clipped', 'clipped'))  # Codex counts bytes
        for harness, chars, opening_chars, line, length, opening, turn in cases:
            with self.subTest(harness=harness, chars=chars, opening=opening_chars, length=length):
                self._cli('preferences', '--context-chars', chars, '--companion-context-chars', opening_chars)
                body = self._seed_atlas_rules(line, length // len(line))
                diag = self._diagnose('Atlas işi', harness, folder)
                for key, event, expected in (('opening', 'SessionStart', opening), ('turn', 'UserPromptSubmit', turn)):
                    text = self._hook_text(event, 'Atlas işi', harness, folder)
                    self.assertIn('[projects/Atlas/Kurallar.md]\n', text)
                    self.assertEqual('fits' if body in text else 'clipped', expected, (key, 'hook'))
                    self.assertEqual(diag[key]['rule_status'], expected, (key, 'diagnosis'))

    def _seed_atlas_rules(self, line, count):
        body = '# Atlas\n' + line * count + '- Son kural.'
        self._seed_project('Atlas', '---\n{"tetikler": ["Atlas"]}\n---\n' + body + '\n')
        return body

    def test_budget_measurement_counts_the_separate_codex_identity_block(self):
        # The block moves the limit by about a hundred bytes, less than the opening text itself
        # differs between systems: find the last rule file that fits here instead of naming a length.
        folder = self.vault / 'projects/Atlas'
        core = next(self.vault.glob('*/Core.md'))
        core.write_text('# Core\n' + '- Kimlik satiri.\n' * 250, encoding='utf-8', newline='\n')
        path = self.vault / '.codex/hooks.json'
        hooks = json.loads(path.read_text(encoding='utf-8'))
        for group in hooks['hooks']['SessionStart']:
            for handler in group['hooks']:
                handler['additionalContextLimit'] = 4500  # moves Core.md out of the measured opening
        path.write_text(json.dumps(hooks), encoding='utf-8')
        self._cli('preferences', '--context-chars', 12000, '--companion-context-chars', 0)
        line = '- Sade kural burada durur.\n'

        def shown(count):
            body = self._seed_atlas_rules(line, count)
            text = self._hook_text('SessionStart', 'Atlas işi', 'codex', folder)
            self.assertEqual(text.count('- Kimlik satiri.'), 250, 'Core.md has its own block')
            return 'fits' if body in text else 'clipped'

        fits, clipped = 200, 400
        self.assertEqual((shown(fits), shown(clipped)), ('fits', 'clipped'))
        while clipped - fits > 1:
            middle = (fits + clipped) // 2
            if shown(middle) == 'fits':
                fits = middle
            else:
                clipped = middle
        for count, expected in ((fits, 'fits'), (clipped, 'clipped')):
            self._seed_atlas_rules(line, count)
            diag = self._diagnose('Atlas işi', 'codex', folder)
            self.assertEqual(diag['opening']['rule_status'], expected, (count, 'diagnosis'))

    def test_settings_and_budgets_without_room_are_named(self):
        folder = self._seed_project('Atlas', TRIGGERED)
        self.enterContext(patch.object(sys, 'path', [SCRIPTS, *sys.path]))
        import beyin_v3
        import beyin_v3_companion
        store = beyin_v3.MemoryStore(self.state, self.vault, read_only=True)
        beyin_v3_companion.save_context(self.state, 0)  # the opening uses the 60 characters below too
        tight = beyin_v3_companion.diagnose_project_rule_query(store, 'claude', 'Atlas', 60, cwd=folder)
        for key in ('opening', 'turn'):
            self.assertEqual((tight[key]['status'], tight[key]['rule_status'], tight[key]['share']),
                             ('matched', 'no_room', 0))

        self._cli('preferences', '--context-mode', 'session')
        diag = self._diagnose('Atlas', cwd=folder)
        self.assertEqual(diag['opening']['status'], 'matched')
        self.assertEqual(diag['turn']['status'], 'context_mode_session')
        self.assertIsNone(diag['turn']['project'])
        self.assertIn('bağlam modu "session"', self._human('--harness', 'codex', '--query', 'Atlas'))

        self._cli('preferences', '--context-mode', 'off')
        for broken, status, human in ((False, 'context_off', 'bağlam modu kapalı'),
                                      (True, 'preferences_invalid', 'ayarlar geçersiz')):
            if broken:
                (self.vault / '.beyin-preferences.json').write_text('{', encoding='utf-8')
            with self.subTest(status=status):
                self.assertEqual(self._diagnose('Atlas'), {
                    'harness': 'codex', 'measurement': 'reference_only', 'status': status})
                self.assertIn(human, self._human('--query', 'Atlas'))

    def test_privacy_and_read_only_guarantees(self):
        private = self._seed_project(
            'GizliProje', '---\n{"visibility": "private", "tetikler": ["gizlianahtar"]}\n---\n- PRIVATE_SECRET_RULE\n')
        self._seed_project('Atlas', TRIGGERED + '- PUBLIC_SECRET_BODY\n')

        raw = self._cli('doctor', '--harness', 'codex', '--query', 'GizliProje gizlianahtar', cwd=private)
        self.assertNotIn('PRIVATE_SECRET_RULE', raw)
        self.assertNotIn('projects/GizliProje/Kurallar.md', raw)
        diag = json.loads(raw)['project_rule_diagnosis']
        self.assertNotEqual(diag['turn']['status'], 'matched')
        self.assertEqual(diag['opening'].get('rule_status'), 'unavailable')

        before = snapshot(self.vault)
        human = self._human('--harness', 'codex', '--query', 'Atlas UNIQUE_UNSAVED_QUERY_TOKEN')
        self.assertNotIn('PUBLIC_SECRET_BODY', human)
        self.assertNotIn('UNIQUE_UNSAVED_QUERY_TOKEN', human)
        self.assertEqual(snapshot(self.vault), before)
        for path in self.state.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'UNIQUE_UNSAVED_QUERY_TOKEN', path.read_bytes(), f'Query persisted in {path}')

    def test_wrapper_human_output_explains_and_keeps_attention_count(self):
        self._seed_project('Atlas', ATLAS)
        plain = self._human()
        self.assertNotIn('Proje kuralı sorgu teşhisi', plain)
        human = self._human('--harness', 'codex', '--query', 'Atlas geliştirme')
        self.assertEqual(human.splitlines()[0], plain.splitlines()[0])
        for part in ('Proje kuralı sorgu teşhisi', 'codex', 'gerçek istemci teslimatı',
                     'komutun çalıştığı klasör bir projeye ait değil', 'tetikler'):
            self.assertIn(part, human)


if __name__ == '__main__':
    unittest.main()
