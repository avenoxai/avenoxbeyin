from contextlib import chdir
import json, os
from pathlib import Path
import sys, tempfile, unittest
from unittest.mock import patch
from v3_package_helpers import ROOT, isolated_env
sys.path.insert(0, str(ROOT / 'scripts'))
import evaluate_v3_decisions as decisions

class EvalDecisionsTildeTest(unittest.TestCase):
    def test_main_expands_tilde_for_source_and_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home'
            src = home / 'checkout'
            src.mkdir(parents=True)
            argv = ['decisions', '--source', '~/checkout', '--output', '~/reports/decision.json', '--repetitions', '1']

            def result(source, fixture, mode, ablation, repetitions):
                return dict(mode=mode, ablation=ablation, results=dict(turns={}, manual={}),
                            stability=dict(turns={}, manual={}), raw=[])
            with (chdir(tmp), patch.dict(os.environ, isolated_env(home), clear=True),
                  patch.object(decisions, 'experiment', side_effect=result) as calls, patch.object(sys, 'argv', argv)):
                decisions.main()
                self.assertFalse(Path('~').exists())
            self.assertEqual(Path(calls.call_args_list[0].args[0]).resolve(), src.resolve())
            saved = json.loads((home / 'reports/decision.json').read_bytes())
            self.assertEqual(Path(saved['source']).resolve(), src.resolve())
