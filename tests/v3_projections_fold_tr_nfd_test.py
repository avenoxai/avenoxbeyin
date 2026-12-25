from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_projections as projections  # noqa: E402


class ProjectionsFoldTrNfdTest(unittest.TestCase):
    def test_check_instruction_conflicts_detects_nfd_turkish_rules(self):
        rules = (
            'knowledge/ klasörünü derleyici yönetir.',
            'knowledge/ klasörünü derleyici günceller.',
            'knowledge/ notlarını elle düzenlemeyin.',
        )
        for sentence in rules:
            with self.subTest(sentence=sentence):
                with tempfile.TemporaryDirectory(prefix='avx-proj-nfd-') as tmp:
                    vault = Path(tmp)
                    nfd = unicodedata.normalize('NFD', sentence)
                    (vault / 'AGENTS.md').write_text(nfd + '\n', encoding='utf-8')
                    conflicts = projections.check_instruction_conflicts(vault)
                    self.assertEqual(len(conflicts), 1, f'expected conflict for NFD: {nfd!r}')
                    self.assertEqual(conflicts[0]['file'], 'AGENTS.md')
                    self.assertEqual(conflicts[0]['reason'], 'legacy_v2_compiler_instruction')

    def test_check_instruction_conflicts_ignores_v3_rule_in_nfd(self):
        with tempfile.TemporaryDirectory(prefix='avx-proj-nfd-ok-') as tmp:
            vault = Path(tmp)
            text = unicodedata.normalize('NFD', 'knowledge/ notlarına dokunmadan önce oku.')
            (vault / 'CLAUDE.md').write_text(text + '\n', encoding='utf-8')
            self.assertEqual(projections.check_instruction_conflicts(vault), [])


if __name__ == '__main__':
    unittest.main()
