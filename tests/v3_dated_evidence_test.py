"""Contracts for the offline example, not a requirement to keep missing evidence."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bench'))
import dated_evidence as probe


class DatedEvidenceTest(unittest.TestCase):
    def checked(self, source):
        return set(probe.labels(probe.check_sections(source, probe.TOPICS)))

    def test_scope_and_dates(self):
        for case, expected in [
            ('early', {'box', 'open'}),
            ('late', {'box', 'open', 'date'}),
            ('short', {'box', 'open', 'date'}),
            ('revised', {'box', 'closed', 'date'}),
            ('reversed', {'box', 'closed', 'date'}),
        ]:
            with self.subTest(case=case):
                self.assertEqual(self.checked(probe.note(case)), expected)

    def test_other_subject_is_not_a_resolution(self):
        source = probe.note('early') + f'## 2032-04-20 · Erik fırını rota seçimi\n{probe.CLOSED}\n'
        self.assertEqual(self.checked(source), {'box', 'open'})

    def test_tie_is_not_resolved_by_order(self):
        source = probe.note('early')
        conflict = f'## 2032-04-09 · Limon fırını rota seçimi\n{probe.CLOSED}\n'
        for text in (source + conflict, conflict + source):
            self.assertEqual(self.checked(text), {'box'})


if __name__ == '__main__':
    unittest.main()
