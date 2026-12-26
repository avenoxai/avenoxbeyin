"""panel.py ozet --days must reject values outside [0, 3650] cleanly."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / 'extras/kullanim-paneli/panel.py'
sys.path.insert(0, str(PANEL.parent))
spec = importlib.util.spec_from_file_location('kullanim_paneli_ozet_days_bounds', PANEL)
panel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)


class PanelOzetDaysBoundsTest(unittest.TestCase):
    def test_out_of_range_days_are_rejected_by_argparse(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            projects = Path(tmp) / 'projects'
            projects.mkdir()
            for bad in ('10000000', '-10', '3651', '-1'):
                with self.subTest(days=bad), self.assertRaises(SystemExit) as caught:
                    panel.main(['ozet', '--days', bad, '--state', str(state), '--projects-dir', str(projects)])
                self.assertEqual(caught.exception.code, 2)

    def test_valid_boundary_days_succeed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            projects = Path(tmp) / 'projects'
            projects.mkdir()
            for good in ('0', '3650'):
                with self.subTest(days=good):
                    self.assertEqual(
                        panel.main(['ozet', '--json', '--days', good, '--state', str(state), '--projects-dir', str(projects)]),
                        0,
                    )


if __name__ == '__main__':
    unittest.main()
