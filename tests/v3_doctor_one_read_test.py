"""Doctor's reports on the notes read the index once together, not once each."""
from collections import Counter
from pathlib import Path
import runpy
import sys
import unittest

from v3_in_process import fresh_runtime
from v3_package_helpers import ROOT, ScratchDirectory, isolated_env


class DoctorOneReadTest(unittest.TestCase):
    def test_the_reports_share_one_read_of_the_index(self):
        root = Path(self.enterContext(ScratchDirectory()))
        vault, reads = root / 'vault', Counter()
        (vault / 'notes').mkdir(parents=True)
        (vault / 'notes/ret.md').write_text('---\nvalidity: rejected\nsupersedes: [yok]\n---\nReddedildi.\n', encoding='utf-8')

        def count(frame, event, _):
            if event == 'call' and frame.f_code.co_qualname == 'MemoryStore._records':
                reads[id(frame.f_locals['self'])] += 1

        with fresh_runtime(ROOT, isolated_env(root / 'home'), ROOT / 'scripts'):
            main = runpy.run_path(str(ROOT / 'scripts/beyin_v3.py'))['main']
            for command in ('sync', 'doctor'):
                sys.setprofile(count if command == 'doctor' else None)
                try:
                    result, code = main(['--vault', str(vault), '--state', str(root / 'state'), command], return_result=True)
                finally:
                    sys.setprofile(None)
                self.assertEqual(code, 0, result)
        self.assertEqual(max(reads.values()), 1)
        self.assertEqual((result['validity']['ignored_rejection_count'], result['supersedes']['dead_count']), (1, 1))


if __name__ == '__main__':
    unittest.main()
