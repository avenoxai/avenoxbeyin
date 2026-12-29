"""Neither paths nor bodies may send control sequences to the terminal."""
from v3_in_process import run_here, install_here
import io
from pathlib import Path
import sys
import unittest

from v3_package_helpers import ROOT, ScratchDirectory, isolated_env, run_python

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_triage as triage  # noqa: E402

sys.path.append(str(ROOT / 'scripts'))
import beyin_entry as entry

FORBIDDEN = ('\x1b', '\x07', '\x9b', '‮')
OSC_TITLE = '\x1b]0;BEYIN-TITLE\x07'
OSC_CLIPBOARD = '\x1b]52;c;ZWNobyBQV05FRA==\x07'


def leaked(text):
    return [ch for ch in FORBIDDEN if ch in text]


class InstalledHumanOutputTest(unittest.TestCase):
    def test_human_commands_keep_paths_and_text_readable(self):
        root = Path(self.enterContext(ScratchDirectory(prefix='v3-term-'))).resolve()
        vault, state = root / 'vault', root / 'state'
        (vault / 'knowledge').mkdir(parents=True)
        env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        result = install_here(vault, state, env, repeated=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Windows file names cannot hold C0 controls; the bidi override and the body still apply.
        name = 'Ortak ‮' if sys.platform == 'win32' else 'Ortak ' + OSC_CLIPBOARD + OSC_TITLE + ' ‮'
        folder = vault / 'knowledge' / name
        folder.mkdir()
        (folder / 'not.md').write_text(
            '# Plan\nalpha canary \x1b[8mHIDDEN\x1b[0m ‮txt \x9b2J\n'
            'alpha ikinci satir ' + OSC_TITLE + '\n', encoding='utf-8')
        result = run_here(vault / 'beyin.py', ['sync', '--json'], vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        for args in (('triage',), ('context', 'alpha'), ('context', 'alpha', '--list'),
                     ('recap',), ('doctor',), ('audit',), ('lint',)):
            with self.subTest(command=args):
                run = run_python if args[0] in ('triage', 'context') else run_here
                result = run(vault / 'beyin.py', [*args, '--human'], vault, env)
                text = (result.stdout + result.stderr).decode('utf-8', 'replace')
                self.assertEqual(leaked(text), [], text)
                if args[0] in ('triage', 'context'):
                    self.assertEqual(result.returncode, 0, text)
                    lines = text.splitlines()
                    self.assertTrue(any('knowledge/Ortak' in line and 'not.md' in line for line in lines), text)
                if args[0] == 'context':
                    self.assertTrue(any(line.startswith('alpha canary') and 'HIDDEN' in line for line in lines), text)
                    self.assertTrue(any(line.startswith('alpha ikinci satir') for line in lines), text)


class HumanFormatterTest(unittest.TestCase):
    def test_print_human_neutralizes_controls_and_keeps_lines(self):
        stream = io.StringIO()
        entry.print_human('baslik ' + OSC_TITLE + '\nikinci\tsutun ‮ \x9b2J\r\nson\rsatir', stream)
        text = stream.getvalue()
        self.assertEqual(leaked(text), [], repr(text))
        self.assertNotIn('\r', text)
        self.assertEqual(text.splitlines(), ['baslik ?]0;BEYIN-TITLE?', 'ikinci\tsutun ? ?2J', 'son?satir'])

    def test_context_result_is_clean_before_printing(self):
        result = {'records': [{'source': 'notes/a' + OSC_TITLE + '\nsahte satir.md',
                               'text': 'bir\n' + OSC_CLIPBOARD + 'iki‮'}],
                  'hint': 'ipucu ' + OSC_TITLE}
        text = entry.human_result(result, 'context')
        self.assertEqual(leaked(text), [], repr(text))
        lines = text.splitlines()
        self.assertEqual(lines[0], 'notes/a?]0;BEYIN-TITLE? / sahte satir.md')
        self.assertEqual(lines[1:3], ['bir', '?]52;c;ZWNobyBQV05FRA==?iki?'])

    def test_ascii_text_replaces_controls(self):
        self.assertEqual(entry._human_texts().ascii_text('a\x1b]0;x\x07b\x9b'), 'a?]0;x?b?')

    def test_triage_format_human_hides_controls_in_every_field(self):
        evil = 'k/a' + OSC_TITLE + '‮\n  - sahte satir'
        report = {
            'tasks': {'stale_count': 1, 'open_count': 1,
                      'stale_tasks': [{'path': evil, 'title': 'Gorev' + OSC_TITLE, 'age_days': 20}]},
            'digest': {'count': 1, 'items': [{'path': evil, 'title': 'Not ‮'}]},
            'companion': {'last_session': 'oturum ' + OSC_CLIPBOARD},
            'recommendations': ['oneri ' + OSC_TITLE + ' ⁦x⁩'],
        }
        text = triage.format_human(report)
        self.assertEqual(leaked(text), [], repr(text))
        self.assertNotIn('⁦', text)
        self.assertFalse(any(line.startswith('  - sahte satir') for line in text.splitlines()), text)
        self.assertIn('Gorev]0;BEYIN-TITLE', text)


if __name__ == '__main__':
    unittest.main()
