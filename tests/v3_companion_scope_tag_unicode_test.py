"""Unbracketed `kapsam: <ad>` / `scope: <ad>` tags read Turkish project names.

COMPANION-PARITY documents the unbracketed form next to `[kapsam: ...]` and says name comparison
ignores Turkish characters. The SessionStart opening filters the main Kurallar.md with the active
project: a rule tagged for a project whose name starts with a Turkish letter must stay out of every
other project's opening and must reach its own.
"""
from pathlib import Path
import sys
import tempfile
import time
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion
import beyin_v3 as runtime

COMPANION = '🔮 850-Companion'
RULES = ('# Kurallar\n'
         '- SIRKET-MARKER fatura her ay 5inde kesilir kapsam: Şirket\n'
         '- INSAAT-MARKER iskele siparişi cuma verilir kapsam: İnşaat\n'
         '- OZEL-MARKER rapor PDF olsun scope: Özel, Çalışma\n'
         '- ASCII-MARKER yalnız muhasebe kapsam: Muhasebe\n'
         '- GLOBAL-MARKER herkes için\n')


class UnbracketedScopeTagTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-scope-unicode-')
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        (self.vault / COMPANION).mkdir(parents=True)
        self.state = Path(self.tmp.name) / 'state'
        self.state.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        notes = {
            'Core.md': '# Core\nKimlik.\n',
            'Last-Session.md': '## 2026-12-11 00:00 · etiket · abcd1234\nDevir.\n',
            'Threads.md': '## Active Threads\n### Thread: T1\n**Status:** active\n',
            'Journal.md': '# Journal\n## 2026-12-11\nNot.\n',
            'Kurallar.md': RULES,
        }
        for name, body in notes.items():
            source = f'{COMPANION}/{name}'
            (self.vault / source).write_text(body, encoding='utf-8')
            self.store.ingest({'id': name, 'kind': 'note', 'status': 'active', 'text': body,
                               'source': source, 'updated_at': '2026-12-11T00:00:00Z'})

    def opening(self, project):
        return companion.context(self.store, 8000, 'session-1', 'claude', project=project)

    def test_opening_keeps_turkish_scoped_rules_in_their_own_project(self):
        expected = {
            'Muhasebe': {'ASCII-MARKER'},
            'Şirket': {'SIRKET-MARKER'},
            'şirket': {'SIRKET-MARKER'},
            'Sirket': {'SIRKET-MARKER'},
            'İnşaat': {'INSAAT-MARKER'},
            'insaat': {'INSAAT-MARKER'},
            'Özel': {'OZEL-MARKER'},
            'Çalışma': {'OZEL-MARKER'},
            'Başka': set(),
        }
        scoped = {'SIRKET-MARKER', 'INSAAT-MARKER', 'OZEL-MARKER', 'ASCII-MARKER'}
        for project, own in expected.items():
            with self.subTest(project=project):
                text = self.opening(project)
                self.assertIn('GLOBAL-MARKER', text)
                self.assertEqual({marker for marker in scoped if marker in text}, own)

    def test_without_project_every_rule_stays(self):
        text = self.opening(None)
        for marker in ('SIRKET-MARKER', 'INSAAT-MARKER', 'OZEL-MARKER', 'ASCII-MARKER', 'GLOBAL-MARKER'):
            self.assertIn(marker, text)

    def test_rule_scopes_read_whole_turkish_names(self):
        cases = {
            '- x kapsam: Şirket': {'sirket'},
            '- x kapsam: İnşaat': {'insaat'},
            '- x KAPSAM: ÜRETİM-HATTI': {'uretim-hatti'},
            '- x scope: Özel, Çalışma': {'ozel', 'calisma'},
            '- x kapsam: Ğ2_proje': {'g2_proje'},
            # Decomposed text (pasted from a file name) keeps its combining marks in the name.
            unicodedata.normalize('NFD', '- x kapsam: İnşaat'): {'insaat'},
            # A dotted name is read whole; a sentence-ending dot is not part of it.
            '- x kapsam: ali.veli': {'ali.veli'},
            '- x kapsam: backend.': {'backend'},
            '- x kapsam: genel': set(),
            '- x [kapsam: Şirket] y': {'sirket'},
        }
        for text, scopes in cases.items():
            with self.subTest(text=text):
                self.assertEqual(companion.rule_scopes(text), scopes)

    def test_rule_dedup_strips_unbracketed_turkish_tag(self):
        self.assertEqual(companion.SCOPE_TAG.sub('', '- kural kapsam: Şirket'), '- kural ')

    def test_long_unicode_tag_values_stay_linear(self):
        for text in ('- kapsam: ' + 'ş, ' * 20000, '- kapsam: ' + 'ş.' * 20000 + '!',
                     '- scope: ' + 'İ' * 40000 + ' ,' * 20000):
            with self.subTest(size=len(text)):
                started = time.perf_counter()
                companion.rule_scopes(text)
                companion.filter_scoped_rules(text, 'alpha')
                self.assertLess(time.perf_counter() - started, 2.0)


if __name__ == '__main__':
    unittest.main()
