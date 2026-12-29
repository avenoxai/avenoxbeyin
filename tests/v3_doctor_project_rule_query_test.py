"""Tests for Issue #1489: read-only doctor diagnosis for project-rule matching and budgets."""
import json, sys
from v3_entry_test import InstalledCase, ROOT
from v3_package_helpers import patient_hook, run_python, snapshot
from v3_in_process import run_here
CLI = ROOT / 'scripts/beyin_v3.py'
COMPANION = '🔮 850-Companion'

class DoctorProjectRuleQueryTest(InstalledCase):
    def setUp(self):
        super().setUp()
        self.hook = patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py')
    def _run_cli(self, *args, cwd=ROOT):
        return run_here(CLI, ['--vault', self.vault, '--state', self.state, '--json', *args], cwd, self.env)
    def _diagnose(self, query, harness='codex', cwd=None):
        res = self._run_cli('doctor', '--harness', harness, '--query', query, cwd=cwd or self.vault)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)['project_rule_diagnosis']
    def _hook_text(self, event, query, harness, cwd):
        payload = {'hook_event_name': event, 'session_id': f'parity-{event}', 'cwd': str(cwd)}
        if event == 'UserPromptSubmit' or harness in ('hermes', 'opencode'):
            payload['prompt'] = query
        res = run_here(self.hook, ['--vault', self.vault, '--state', self.state, '--harness', harness],
                         cwd, self.env, payload)
        self.assertEqual(res.returncode, 0, res.stderr)
        output = json.loads(res.stdout)
        text = output.get('hookSpecificOutput', {}).get('additionalContext', '')
        if event == 'SessionStart' or output and not text.startswith('Project rules ['):
            self.assertIn('Receipt session=', text)
        return text
    def _hook_projects(self, event, query, harness, cwd):
        text = self._hook_text(event, query, harness, cwd)
        return {path.name for path in (self.vault / 'projects').iterdir()
                if f'[projects/{path.name}/Kurallar.md]\n' in text}
    def _assert_matches_hook(self, query, harness='codex', cwd=None):
        cwd = cwd or self.vault
        diag = self._diagnose(query, harness, cwd)
        for key, event in (('opening', 'SessionStart'), ('turn', 'UserPromptSubmit')):
            claimed = {diag[key]['project']} if diag[key]['status'] == 'matched' else set()
            self.assertEqual(claimed, self._hook_projects(event, query, harness, cwd), (key, harness, query))
        return diag
    def _seed_project(self, name, body, *, sync=True):
        proj = self.vault / 'projects' / name
        proj.mkdir(parents=True, exist_ok=True)
        (proj / 'Kurallar.md').write_text(body, encoding='utf-8', newline='\n')  # one length on Windows too
        if sync:
            self.beyin_json('sync')

    def test_default_doctor_unchanged_without_query(self):
        self.assertNotIn('project_rule_diagnosis', self.doctor())
        self.assertNotIn('Proje kuralı sorgu teşhisi', self.beyin('doctor', '--human'))
    def test_harness_without_query_errors(self):
        res = self._run_cli('doctor', '--harness', 'codex')
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('--query', res.stderr.decode('utf-8', errors='replace'))
    def test_rules_without_triggers(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        folder = self.vault / 'projects/Atlas'
        for harness in ('codex', 'claude'):
            with self.subTest(harness):
                d = self._assert_matches_hook('Atlas geliştirme', harness)
                self.assertEqual((d['measurement'], d['harness']), ('reference_only', harness))
                self.assertIsNone(d['active_project'])
                self.assertEqual(d['opening'], {'status': 'no_active_project', 'project': None})
                self.assertEqual((d['turn']['status'], d['turn']['project']), ('not_triggered', None))
                d = self._assert_matches_hook('tamamen alakasiz soru', harness, folder)
                self.assertEqual((d['active_project'], d['turn']['status']), ('Atlas', 'no_match'))
                self.assertEqual((d['opening']['matched_via'], d['opening']['rule_status']), ('folder', 'fits'))
        self._seed_project('Beta', '# Beta\n- Beta kuralı.\n')
        for harness in ('codex', 'claude'):
            d = self._assert_matches_hook('Atlas nerede kaldık?', harness)
            turn = d['turn']
            self.assertEqual((turn['project'], turn['path'], turn['rule_status']), ('Atlas', 'opening', 'fits'))
            self.assertEqual(d['turn_budget'], d['opening_budget'])
        d = self._assert_matches_hook('Atlas nerede kaldık?', cwd=self.vault / 'projects/Beta')
        self.assertEqual(d['turn']['project'], 'Beta')
    def test_another_active_project_drops_the_trigger(self):
        for name in ('Atlas', 'Beta'):
            self._seed_project(name, f'---\n{{"tetikler": ["{name}"]}}\n---\n# {name}\n- {name} kuralı.\n')
        folder = self.vault / 'projects/Atlas'
        for harness in ('codex', 'claude'):
            diag = self._assert_matches_hook('Beta geliştirme', harness, folder)
            self.assertEqual((diag['opening']['project'], diag['turn']['status'], diag['turn']['triggered_project']),
                             ('Atlas', 'other_active_project', 'Beta'))
        diag = self._assert_matches_hook('Atlas geliştirme', cwd=folder)
        self.assertEqual(diag['turn']['project'], 'Atlas')
        wrap = run_python(self.vault / 'beyin.py', ['doctor', '--human', '--query', 'Beta geliştirme'], folder, self.env)
        self.assertEqual(wrap.returncode, 0, wrap.stderr)
        self.assertIn('Beta tetiklendi, ancak çalışma klasörü Atlas', wrap.stdout.decode())
    def test_clients_that_open_with_the_first_prompt(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        for harness in ('hermes', 'opencode'):
            diag = self._assert_matches_hook('Atlas geliştirme', harness)
            self.assertEqual((diag['opening']['project'], diag['opening']['matched_via']), ('Atlas', 'name'))
    def test_project_rules_still_open_with_the_companion_off(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        (self.vault / '.beyin-parts.json').write_text(
            json.dumps({'version': 1, 'parts': {'seed/companion': 'off'}}), encoding='utf-8')
        diag = self._assert_matches_hook('Atlas nerede kaldık?', cwd=self.vault / 'projects/Atlas')
        for key in ('opening', 'turn'):
            self.assertEqual((diag[key]['project'], diag[key]['rule_status']), ('Atlas', 'fits'))
    def test_project_with_tetikler_matches_in_turn(self):
        self._seed_project('Atlas',
            '---\n{"tetikler": ["Atlas", "gelistirme"]}\n---\n# Atlas Kuralları\n- Atlas geliştirme kuralı.\n')
        diag = self._assert_matches_hook('Atlas geliştirme')
        self.assertEqual((diag['opening']['status'], diag['turn']['status'], diag['turn']['path']),
                         ('no_active_project', 'matched', 'trigger'))
        self.assertEqual((diag['turn']['project'], diag['turn']['rule_status']), ('Atlas', 'fits'))
    def test_ambiguous_projects_and_turn_trigger_interaction(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        self._seed_project('Beta', '# Beta\n- Beta kuralı.\n')
        self.assertEqual(self._assert_matches_hook('Atlas ve Beta')['turn']['status'], 'not_triggered')
        diag = self._assert_matches_hook('Atlas ve Beta nerede kaldık?')
        self.assertEqual((diag['turn']['status'], diag['turn']['conflict_count']), ('ambiguous', 2))
        self._seed_project('Atlas', '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n- Atlas kuralı.\n')
        diag = self._assert_matches_hook('Atlas ve Beta')
        self.assertEqual((diag['turn']['status'], diag['turn']['conflict_count']), ('ambiguous', 2))
    def test_unrelated_query_reports_no_match(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        diag = self._assert_matches_hook('tamamen alakasiz soru', 'claude')
        self.assertEqual((diag['opening']['status'], diag['turn']['status']), ('no_active_project', 'no_match'))
        self.assertIsNone(diag['turn']['project'])
    def test_failed_diagnosis_keeps_the_completed_opening_results(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        plain = json.loads(self._run_cli('doctor').stdout.decode())
        from unittest.mock import Mock

        def prepare():
            sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
            import beyin_v3_companion
            beyin_v3_companion.diagnose_project_rule_query = patcher
        patcher = Mock(side_effect=RuntimeError('SECRET_DETAIL'))
        args = ['--vault', self.vault, '--state', self.state, '--json', 'doctor', '--query', 'Atlas']
        res = run_here(CLI, args, self.vault, self.env, prepare=prepare)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn(b'SECRET_DETAIL', res.stdout)
        data = json.loads(res.stdout)
        self.assertEqual(data['project_rule_diagnosis'], {
            'status': 'unavailable', 'error': 'RuntimeError', 'harness': 'claude', 'measurement': 'reference_only'})
        self.assertNotEqual(plain['companion_rules_opening']['status'], 'unavailable')
        for key in ('companion_rules_opening', 'companion_opening'):
            self.assertEqual(data[key], plain[key])
    def test_before_the_first_sync_the_opening_is_not_synced_instead_of_an_error(self):
        state = self.root / 'fresh-state'
        for existing in (False, True):  # no index file, and one that was never initialized
            if existing:
                state.mkdir()
                (state / 'memory.sqlite3').touch()
            args = ['--vault', self.vault, '--state', state]
            res = run_here(CLI, [*args, '--json', 'doctor', '--query', 'Atlas'], self.vault, self.env)
            self.assertEqual(res.returncode, 0, res.stderr)
            data = json.loads(res.stdout)
            for key in ('companion_rules_opening', 'companion_opening'):
                self.assertEqual(data[key], {'status': 'not_synced'})
            self.assertEqual(data['project_rule_diagnosis'], {
                'status': 'not_synced', 'harness': 'claude', 'measurement': 'reference_only'})
        from v3_entry_test import load_entry
        [line] = load_entry()._human_texts().project_rule_diagnosis_lines(data['project_rule_diagnosis'])
        self.assertIn('beyin.py sync', line)
    def test_tight_budget(self):
        self._seed_atlas_rules('- Atlas kural satırı.\n', 200)
        self.beyin('preferences', '--context-chars', '2000')
        diag = self._assert_matches_hook('Atlas', cwd=self.vault / 'projects/Atlas')
        for field in ('opening', 'turn'):
            item = diag[field]
            self.assertEqual((item['status'], item['rule_status'], item['clipped']), ('matched', 'clipped', True))
    def test_a_trigger_word_that_is_not_the_name_matches(self):
        self._seed_project('Atlas', '---\n{"tetikler": ["füzyon"]}\n---\n# Atlas\n- Atlas kuralı.\n')
        diag = self._assert_matches_hook('Füzyon planı')
        self.assertEqual((diag['turn']['matched_via'], diag['turn']['rule_status']), ('trigger', 'fits'))
    def test_budget_measurement_follows_the_hook_at_each_limit(self):
        folder = self.vault / 'projects/Atlas'
        plain, turkish = '- Sade kural burada durur.\n', '- şğüöçı İĞÜŞÖÇ ğüşöçı.\n'
        cases = (('claude', 4000, 0, plain, 2000, 'fits', 'clipped'),  # a prompt gives rules a third
                 ('claude', 12000, 0, plain, 3500, 'fits', 'clipped'),  # of what the client shows
                 ('claude', 12000, 3000, plain, 2900, 'clipped', 'fits'),  # a separate opening budget
                 ('codex', 12000, 0, turkish, 6500, 'clipped', 'clipped'))  # Codex counts bytes
        for harness, chars, opening_chars, line, length, opening, turn in cases:
            with self.subTest(harness=harness, chars=chars, opening=opening_chars, length=length):
                saved = self._run_cli('preferences', '--context-chars', chars, '--companion-context-chars', opening_chars)
                self.assertEqual(saved.returncode, 0, saved.stderr)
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
        folder = self.vault / 'projects/Atlas'
        core = next(self.vault.glob('*/Core.md'))
        core.write_text('# Core\n' + '- Kimlik satiri.\n' * 250, encoding='utf-8', newline='\n')
        path = self.vault / '.codex/hooks.json'
        hooks = json.loads(path.read_text(encoding='utf-8'))
        for group in hooks['hooks']['SessionStart']:
            for handler in group['hooks']:
                handler['additionalContextLimit'] = 4500  # moves Core.md out of the measured opening
        path.write_text(json.dumps(hooks), encoding='utf-8')
        saved = self._run_cli('preferences', '--context-chars', 12000, '--companion-context-chars', 0)
        self.assertEqual(saved.returncode, 0, saved.stderr)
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
        self._seed_project('Atlas', '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n- Atlas kuralı.\n')
        sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
        self.addCleanup(sys.path.remove, str(ROOT / 'template/.claude/scripts'))
        import beyin_v3
        import beyin_v3_companion
        store = beyin_v3.MemoryStore(self.state, self.vault, read_only=True)
        beyin_v3_companion.save_context(self.state, 0)  # the opening uses the 60 characters below too
        tight = beyin_v3_companion.diagnose_project_rule_query(
            store, 'claude', 'Atlas', 60, cwd=self.vault / 'projects/Atlas')
        for key in ('opening', 'turn'):
            self.assertEqual((tight[key]['status'], tight[key]['rule_status'], tight[key]['share']),
                             ('matched', 'no_room', 0))
        res = self._run_cli('preferences', '--context-mode', 'off')
        self.assertEqual(res.returncode, 0, res.stderr)
        for broken, status, human in ((False, 'context_off', 'bağlam modu kapalı'),
                                      (True, 'preferences_invalid', 'ayarlar geçersiz')):
            if broken:
                (self.vault / '.beyin-preferences.json').write_text('{', encoding='utf-8')
            with self.subTest(status=status):
                self.assertEqual(self._diagnose('Atlas'), {
                    'harness': 'codex', 'measurement': 'reference_only', 'status': status})
                self.assertIn(human, self.beyin('doctor', '--human', '--query', 'Atlas'))

    def test_privacy_and_read_only_guarantees(self):
        self._seed_project('GizliProje',
            '---\n{"visibility": "private", "tetikler": ["gizlianahtar"]}\n---\n- PRIVATE_SECRET_RULE\n')
        self._seed_project('Atlas',
            '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n- PUBLIC_SECRET_BODY\n')
        # Check private project does not leak body or source, nor match turn trigger
        res_priv = self._run_cli('doctor', '--harness', 'codex', '--query', 'GizliProje gizlianahtar',
                                 cwd=self.vault / 'projects/GizliProje')
        self.assertEqual(res_priv.returncode, 0, res_priv.stderr)
        raw_priv = res_priv.stdout.decode()
        self.assertNotIn('PRIVATE_SECRET_RULE', raw_priv)
        self.assertNotIn('projects/GizliProje/Kurallar.md', raw_priv)
        priv_diag = json.loads(raw_priv)['project_rule_diagnosis']
        self.assertNotEqual(priv_diag['turn']['status'], 'matched')
        self.assertEqual(priv_diag['opening'].get('rule_status'), 'unavailable')
        before_vault = snapshot(self.vault)
        human_out = self.beyin('doctor', '--human', '--harness', 'codex', '--query', 'Atlas UNIQUE_UNSAVED_QUERY_TOKEN')
        self.assertNotIn('PUBLIC_SECRET_BODY', human_out)
        self.assertNotIn('UNIQUE_UNSAVED_QUERY_TOKEN', human_out)
        self.assertEqual(snapshot(self.vault), before_vault)
        for p in self.state.rglob('*'):
            if p.is_file():
                self.assertNotIn(b'UNIQUE_UNSAVED_QUERY_TOKEN', p.read_bytes(), f'Query persisted in {p}')

    def test_wrapper_human_output_explains_and_keeps_attention_count(self):
        self._seed_project('Atlas', '# Atlas\n- Sade kural.\n')
        base_first_line = self.beyin('doctor', '--human').splitlines()[0]
        human = self.beyin('doctor', '--human', '--harness', 'codex', '--query', 'Atlas geliştirme')
        self.assertEqual(human.splitlines()[0], base_first_line)
        for fragment in ('Proje kuralı sorgu teşhisi', 'codex', 'gerçek istemci teslimatı'):
            self.assertIn(fragment, human)
        self.includes(human, 'komutun çalıştığı klasör bir projeye ait değil', 'tetikler')
    def test_session_context_mode_explains_turn_skipped(self):
        self._seed_project('Atlas',
            '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n- Sade kural.\n')
        pref_res = self._run_cli('preferences', '--context-mode', 'session')
        self.assertEqual(pref_res.returncode, 0, pref_res.stderr)
        diag = self._diagnose('Atlas', cwd=self.vault / 'projects/Atlas')
        self.assertEqual((diag['opening']['status'], diag['turn']['status']), ('matched', 'context_mode_session'))
        self.assertIsNone(diag['turn']['project'])
        human = self.beyin('doctor', '--human', '--harness', 'codex', '--query', 'Atlas')
        self.assertIn('bağlam modu "session"', human)
