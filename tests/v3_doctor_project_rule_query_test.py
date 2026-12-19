"""Tests for Issue #1489: read-only doctor diagnosis for project-rule matching and budgets."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

from v3_package_helpers import install, isolated_env, run_python, snapshot

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'scripts/beyin_v3.py'
COMPANION = '🔮 850-Companion'


class DoctorProjectRuleQueryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-doctor-proj-query-')
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.vault = base / 'vault'
        self.vault.mkdir()
        self.state = base / 'state'
        self.env = isolated_env(base / 'home')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))

    def _run_cli(self, *args):
        return run_python(CLI, ['--vault', self.vault, '--state', self.state, '--json', *args], ROOT, self.env)

    def _run_wrapper(self, *args):
        return run_python(self.vault / 'beyin.py', list(args), self.vault, self.env)

    def _seed_project(self, name, body, *, sync=True):
        proj = self.vault / 'projects' / name
        proj.mkdir(parents=True, exist_ok=True)
        (proj / 'Kurallar.md').write_text(body, encoding='utf-8')
        if sync:
            res = self._run_cli('sync')
            self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))

    def test_default_doctor_unchanged_without_query(self):
        res = self._run_cli('doctor')
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        data = json.loads(res.stdout.decode('utf-8'))
        self.assertNotIn('project_rule_diagnosis', data)

        wrap = self._run_wrapper('doctor', '--human')
        self.assertEqual(wrap.returncode, 0, wrap.stderr.decode('utf-8', errors='replace'))
        human = wrap.stdout.decode('utf-8')
        self.assertNotIn('Proje kuralı sorgu teşhisi', human)

    def test_harness_without_query_errors(self):
        res = self._run_cli('doctor', '--harness', 'codex')
        self.assertNotEqual(res.returncode, 0)
        err = res.stderr.decode('utf-8', errors='replace')
        self.assertIn('--query', err)

    def test_project_without_tetikler_opens_but_not_triggered_in_turn(self):
        self._seed_project('Atlas', '# Atlas Kuralları\n- Atlas için her zaman sade tut.\n')

        res = self._run_cli('doctor', '--harness', 'codex', '--query', 'Atlas geliştirme')
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        data = json.loads(res.stdout.decode('utf-8'))

        diag = data.get('project_rule_diagnosis')
        self.assertIsInstance(diag, dict)
        self.assertEqual(diag['measurement'], 'reference_only')
        self.assertEqual(diag['harness'], 'codex')

        opening = diag['opening']
        self.assertEqual(opening['status'], 'matched')
        self.assertEqual(opening['project'], 'Atlas')
        self.assertEqual(opening['rule_status'], 'fits')
        self.assertIs(opening['clipped'], False)

        turn = diag['turn']
        self.assertEqual(turn['status'], 'not_triggered')
        self.assertIsNone(turn['project'])

    def test_project_with_tetikler_matches_both_opening_and_turn(self):
        self._seed_project(
            'Atlas',
            '---\n{"tetikler": ["Atlas", "gelistirme"]}\n---\n# Atlas Kuralları\n- Atlas geliştirme kuralı.\n',
        )

        res = self._run_cli('doctor', '--harness', 'codex', '--query', 'Atlas geliştirme')
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        diag = json.loads(res.stdout.decode('utf-8'))['project_rule_diagnosis']

        self.assertEqual(diag['opening']['status'], 'matched')
        self.assertEqual(diag['opening']['project'], 'Atlas')
        self.assertEqual(diag['turn']['status'], 'matched')
        self.assertEqual(diag['turn']['project'], 'Atlas')
        self.assertEqual(diag['turn']['rule_status'], 'fits')

    def test_ambiguous_projects_and_turn_trigger_interaction(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')
        self._seed_project('Beta', '# Beta\n- Beta kuralı.\n')

        res = self._run_cli('doctor', '--harness', 'codex', '--query', 'Atlas ve Beta')
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        diag = json.loads(res.stdout.decode('utf-8'))['project_rule_diagnosis']
        self.assertEqual(diag['opening']['status'], 'ambiguous')
        self.assertEqual(diag['opening']['conflict_count'], 2)
        self.assertEqual(diag['turn']['status'], 'not_triggered')

        # Once one project adds tetikler, both projects still match query -> ambiguous in turn too
        self._seed_project(
            'Atlas',
            '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n- Atlas kuralı.\n',
        )
        res2 = self._run_cli('doctor', '--harness', 'codex', '--query', 'Atlas ve Beta')
        self.assertEqual(res2.returncode, 0, res2.stderr.decode('utf-8', errors='replace'))
        diag2 = json.loads(res2.stdout.decode('utf-8'))['project_rule_diagnosis']
        self.assertEqual(diag2['opening']['status'], 'ambiguous')
        self.assertEqual(diag2['opening']['conflict_count'], 2)
        self.assertEqual(diag2['turn']['status'], 'ambiguous')
        self.assertEqual(diag2['turn']['conflict_count'], 2)

    def test_unrelated_query_reports_no_match(self):
        self._seed_project('Atlas', '# Atlas\n- Atlas kuralı.\n')

        res = self._run_cli('doctor', '--harness', 'claude', '--query', 'tamamen alakasiz soru')
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        diag = json.loads(res.stdout.decode('utf-8'))['project_rule_diagnosis']
        self.assertEqual(diag['opening']['status'], 'no_match')
        self.assertIsNone(diag['opening']['project'])
        self.assertEqual(diag['turn']['status'], 'no_match')
        self.assertIsNone(diag['turn']['project'])

    def test_clipping_detected_in_turn_and_tight_opening(self):
        long_rules = '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n' + '\n'.join(
            f'- Atlas kural satırı numara {i}: tüm belgelerde tutarlı biçimi koru ve eksik bırakma.'
            for i in range(1, 50)
        )
        self._seed_project('Atlas', long_rules)

        # Tight budget (~2000) clips both opening and normal turn (2000 // 3 = 666)
        pref_res = self._run_cli('preferences', '--context-chars', '2000')
        self.assertEqual(pref_res.returncode, 0, pref_res.stderr.decode('utf-8', errors='replace'))

        res = self._run_cli('doctor', '--harness', 'codex', '--query', 'Atlas')
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        diag = json.loads(res.stdout.decode('utf-8'))['project_rule_diagnosis']

        self.assertEqual(diag['opening']['status'], 'matched')
        self.assertEqual(diag['opening']['rule_status'], 'clipped')
        self.assertIs(diag['opening']['clipped'], True)

        self.assertEqual(diag['turn']['status'], 'matched')
        self.assertEqual(diag['turn']['rule_status'], 'clipped')
        self.assertIs(diag['turn']['clipped'], True)
        self.assertLess(diag['turn']['share'], diag['turn']['chars'])

    def test_privacy_and_read_only_guarantees(self):
        self._seed_project(
            'GizliProje',
            '---\n{"visibility": "private", "tetikler": ["gizlianahtar"]}\n---\n- PRIVATE_SECRET_RULE\n',
        )
        self._seed_project(
            'Atlas',
            '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n- PUBLIC_SECRET_BODY\n',
        )

        # Check private project does not leak body or source, nor match turn trigger
        res_priv = self._run_cli('doctor', '--harness', 'codex', '--query', 'GizliProje gizlianahtar')
        self.assertEqual(res_priv.returncode, 0, res_priv.stderr.decode('utf-8', errors='replace'))
        raw_priv = res_priv.stdout.decode('utf-8')
        self.assertNotIn('PRIVATE_SECRET_RULE', raw_priv)
        self.assertNotIn('projects/GizliProje/Kurallar.md', raw_priv)
        priv_diag = json.loads(raw_priv)['project_rule_diagnosis']
        self.assertNotEqual(priv_diag['turn']['status'], 'matched')
        self.assertEqual(priv_diag['opening'].get('rule_status'), 'unavailable')

        # Snapshot vault + state before running with unique unsaved query token
        # Warm doctor once so passive doctor metadata (if any) settles, or snapshot right after sync
        before_vault = snapshot(self.vault)
        res_pub = self._run_wrapper('doctor', '--human', '--harness', 'codex', '--query', 'Atlas UNIQUE_UNSAVED_QUERY_TOKEN')
        self.assertEqual(res_pub.returncode, 0, res_pub.stderr.decode('utf-8', errors='replace'))
        human_out = res_pub.stdout.decode('utf-8')
        self.assertNotIn('PUBLIC_SECRET_BODY', human_out)
        self.assertNotIn('UNIQUE_UNSAVED_QUERY_TOKEN', human_out)
        self.assertEqual(snapshot(self.vault), before_vault)

        # Ensure query string is not saved anywhere inside state directory
        for p in self.state.rglob('*'):
            if p.is_file():
                content = p.read_bytes()
                self.assertNotIn(b'UNIQUE_UNSAVED_QUERY_TOKEN', content, f'Query persisted in {p}')

    def test_wrapper_human_output_explains_and_keeps_attention_count(self):
        self._seed_project('Atlas', '# Atlas\n- Sade kural.\n')

        base_wrap = self._run_wrapper('doctor', '--human')
        self.assertEqual(base_wrap.returncode, 0, base_wrap.stderr.decode('utf-8', errors='replace'))
        base_first_line = base_wrap.stdout.decode('utf-8').splitlines()[0]

        diag_wrap = self._run_wrapper('doctor', '--human', '--harness', 'codex', '--query', 'Atlas geliştirme')
        self.assertEqual(diag_wrap.returncode, 0, diag_wrap.stderr.decode('utf-8', errors='replace'))
        human = diag_wrap.stdout.decode('utf-8')

        self.assertEqual(human.splitlines()[0], base_first_line)
        self.assertIn('Proje kuralı sorgu teşhisi', human)
        self.assertIn('codex', human)
        self.assertIn('gerçek istemci teslimatı', human)
        self.assertIn('Atlas', human)
        self.assertIn('tetikler', human)

    def test_session_context_mode_explains_turn_skipped(self):
        self._seed_project(
            'Atlas',
            '---\n{"tetikler": ["Atlas"]}\n---\n# Atlas\n- Sade kural.\n',
        )
        pref_res = self._run_cli('preferences', '--context-mode', 'session')
        self.assertEqual(pref_res.returncode, 0, pref_res.stderr.decode('utf-8', errors='replace'))

        res = self._run_cli('doctor', '--harness', 'codex', '--query', 'Atlas')
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        diag = json.loads(res.stdout.decode('utf-8'))['project_rule_diagnosis']
        self.assertEqual(diag['opening']['status'], 'matched')
        self.assertEqual(diag['turn']['status'], 'context_mode_session')
        self.assertIsNone(diag['turn']['project'])

        wrap = self._run_wrapper('doctor', '--human', '--harness', 'codex', '--query', 'Atlas')
        self.assertEqual(wrap.returncode, 0, wrap.stderr.decode('utf-8', errors='replace'))
        self.assertIn('bağlam modu "session"', wrap.stdout.decode('utf-8'))


if __name__ == '__main__':
    unittest.main()
