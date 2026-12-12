"""Link readers stay linear on a long run of '[' (a pasted array, ASCII art, a fuzz dump).

A label class that also accepted '[' let every bracket on a line open a candidate that scanned to
the end of the line, so one planted note made `audit`, `doctor` (rejected inference citations,
instruction-file links) and the graph check spend minutes of CPU. The readers must finish quickly
on that input and still read ordinary links the same way.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3  # noqa: E402
import beyin_v3_audit as audit  # noqa: E402
import beyin_v3_references as references  # noqa: E402

# Quadratic readers spend tens of seconds on this; linear ones a few milliseconds.
RUN = 150_000
LIMIT = 10.0
HOSTILE = ('[' * RUN, '[a' * (RUN // 2), '[[' * (RUN // 2) + 'x', '[' * RUN + '](', '[[\n' * (RUN // 3),
           '[a](<' * (RUN // 5))


def _graf():
    spec = importlib.util.spec_from_file_location('beyin_graf_linear_test', SCRIPTS / 'graf_kontrol.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MarkdownLinkLinearTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-link-linear-')
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name) / 'vault'
        self.state = Path(tmp.name) / 'state'
        self.state.mkdir(parents=True)

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        return path

    def assertQuick(self, label, call):
        started = time.monotonic()
        result = call()
        self.assertLess(time.monotonic() - started, LIMIT, label)
        return result

    def test_audit_finishes_on_a_note_with_a_long_bracket_run(self):
        self.write('knowledge/yapistirilan.md', '# Yapistirilan\n\n' + '\n'.join(HOSTILE) + '\n')
        self.write('knowledge/plan.md', '# Plan\n\n[[yapistirilan]] ve [b](yapistirilan.md) bagli.\n')
        report = self.assertQuick('audit', lambda: audit.audit_memory(self.vault, self.state))
        self.assertIsInstance(report, dict)
        for line in HOSTILE:
            self.assertQuick('link keys', lambda: audit._link_keys_from_body(line, 'knowledge/yapistirilan.md'))

    def test_doctor_rejected_citations_finish_on_a_long_bracket_run(self):
        rejected = {'id': 'eski', 'source': 'profil/eski.md', 'kind': 'inference', 'validity': 'rejected',
                    'text': 'Synthetic claim.'}
        records = [rejected,
                   {'id': 'yapistirilan', 'source': 'notlar/yapistirilan.md', 'text': '\n'.join(HOSTILE)},
                   {'id': 'plan', 'source': 'notlar/plan.md', 'text': 'Rests on [a](../profil/eski.md).'}]
        dependents, ambiguous = self.assertQuick('rejected_dependents', lambda: beyin_v3.rejected_dependents(records))
        self.assertEqual([(row['source'], row['link']) for row in dependents],
                         [('notlar/plan.md', '[a](../profil/eski.md)')])
        self.assertEqual(ambiguous, [])

    def test_doctor_instruction_link_check_finishes_on_a_long_bracket_run(self):
        self.write('knowledge/Var.md', '# Var\n')
        self.write('AGENTS.md', '# Talimat\n\n' + '\n'.join(HOSTILE) + '\n[[Yok Not]] [r](docs/yok.md) [[Var]]\n')
        report = self.assertQuick('references', lambda: references.check(self.vault))
        self.assertEqual(sorted(row['target'] for row in report['dead']), ['Yok Not', 'docs/yok.md'])

    def test_graph_check_finishes_on_a_long_bracket_run(self):
        graf = _graf()
        self.write('notlar/Yapistirilan.md', '# Yapistirilan\n\n' + '\n'.join(HOSTILE) + '\n[[Var]] [[Yok Not]]\n')
        self.write('notlar/Var.md', '# Var\n\n[[Yapistirilan]]\n')
        _, broken, _ = self.assertQuick('graf_kontrol', lambda: graf.tara(self.vault))
        self.assertIn('Yok Not', [target for _, target in broken])
        self.assertNotIn('Var', [target for _, target in broken])

    def test_ordinary_links_read_the_same(self):
        body = ('[a](b(c).md) [x](<y z.md> "t") [[w]] [p [q](r.md) [d](https://ornek.test/e.md) '
                '[f](g.md#bolum) \\[h](i.md) ![resim](j.png) [k](<../l.md>) a[[m](n.md)')
        self.assertEqual(audit._link_keys_from_body(body, 'knowledge/ornek.md'),
                         ((True, 'w'), (False, 'knowledge/b(c)'), (False, 'knowledge/y z'),
                          (False, 'knowledge/r'), (False, 'knowledge/g'), (False, 'l'), (False, 'knowledge/n')))
        keys = beyin_v3._link_keys({'text': '[p [q](r.md) ve [[eski|takma]]', 'source': 'notlar/a.md'})
        self.assertEqual(keys, [('[[eski|takma]]', 'eski'), ('[q](r.md)', 'notlar/r.md')])
        self.assertEqual([m.group(1) for m in references.WIKI.finditer('[[a]] [[[b]]] ![[c|d]] [[e\\|f]]')],
                         ['a', 'b', 'c|d', 'e\\|f'])
        self.assertEqual([m.group(1) for m in references.LINK.finditer('[a](b(c).md) [p [q](<r s.md>) ![i](j.png) [t](<u<v.md>)')],
                         ['b(c).md', '<r s.md>', 'j.png', '<u<v.md>'])


if __name__ == '__main__':
    unittest.main()
