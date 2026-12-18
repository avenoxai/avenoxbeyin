"""Human (terminal) output never carries terminal control sequences from vault content.

A note or folder name, or a note body, that the user did not write (shared vault, synced device,
captured page) must not reach the terminal as raw ESC/BEL/C1 or bidi control characters: they can
rewrite the clipboard (OSC 52), the window title (OSC 0) or hide report lines (CSI).
"""
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest

from v3_package_helpers import ROOT, install, isolated_env, run_python

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_triage as triage  # noqa: E402

# ESC, BEL, 8-bit CSI (C1) and the Trojan Source right-to-left override.
FORBIDDEN = ('\x1b', '\x07', '\x9b', '‮')
OSC_TITLE = '\x1b]0;BEYIN-TITLE\x07'
OSC_CLIPBOARD = '\x1b]52;c;ZWNobyBQV05FRA==\x07'


def load_entry():
    spec = importlib.util.spec_from_file_location('v3_terminal_controls_entry', ROOT / 'scripts/beyin_entry.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def leaked(text):
    return [ch for ch in FORBIDDEN if ch in text]


class InstalledHumanOutputTest(unittest.TestCase):
    """Through the installed beyin.py, as a user runs it in a terminal."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix='v3-term-')
        root = Path(cls._tmp.name)
        cls.vault, cls.state = root / 'vault', root / 'state'
        (cls.vault / 'knowledge').mkdir(parents=True)
        cls.env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        result = install(cls.vault, cls.state, cls.env)
        if result.returncode:
            cls._tmp.cleanup()
            raise AssertionError(result.stderr.decode('utf-8', 'replace'))
        # Windows file names cannot hold C0 controls; the bidi override and the body still apply.
        name = 'Ortak ‮' if sys.platform == 'win32' else 'Ortak ' + OSC_CLIPBOARD + OSC_TITLE + ' ‮'
        folder = cls.vault / 'knowledge' / name
        folder.mkdir()
        (folder / 'not.md').write_text(
            '# Plan\nalpha canary \x1b[8mHIDDEN\x1b[0m ‮txt \x9b2J\n'
            'alpha ikinci satir ' + OSC_TITLE + '\n', encoding='utf-8')
        cls.cli('sync', '--json')

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    @classmethod
    def cli(cls, *args):
        return run_python(cls.vault / 'beyin.py', args, cls.vault, cls.env)

    def human(self, *args):
        result = self.cli(*args, '--human')
        text = (result.stdout + result.stderr).decode('utf-8', 'replace')
        self.assertEqual(result.returncode, 0, text)
        return text

    def test_triage_hides_controls_in_paths(self):
        text = self.human('triage')
        self.assertEqual(leaked(text), [], text)
        line = next(line for line in text.splitlines() if 'not.md' in line)
        self.assertIn('knowledge/Ortak', line)

    def test_context_hides_controls_in_source_and_body(self):
        for extra in ((), ('--list',)):
            with self.subTest(extra=extra):
                text = self.human('context', 'alpha', *extra)
                self.assertEqual(leaked(text), [], text)
                lines = text.splitlines()
                self.assertTrue(any('knowledge/Ortak' in line and 'not.md' in line for line in lines), text)
                # The body stays readable and keeps its line structure.
                self.assertTrue(any(line.startswith('alpha canary') and 'HIDDEN' in line for line in lines), text)
                self.assertTrue(any(line.startswith('alpha ikinci satir') for line in lines), text)

    def test_other_read_only_human_commands_stay_clean(self):
        for args in (('recap',), ('doctor',), ('audit',), ('lint',)):
            with self.subTest(command=args):
                result = self.cli(*args, '--human')
                text = (result.stdout + result.stderr).decode('utf-8', 'replace')
                self.assertEqual(leaked(text), [], text)


class HumanFormatterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.entry = load_entry()

    def test_print_human_neutralizes_controls_and_keeps_lines(self):
        stream = io.StringIO()
        self.entry.print_human('baslik ' + OSC_TITLE + '\nikinci\tsutun ‮ \x9b2J\r\nson\rsatir', stream)
        text = stream.getvalue()
        self.assertEqual(leaked(text), [], repr(text))
        self.assertNotIn('\r', text)
        self.assertEqual(text.splitlines(), ['baslik ?]0;BEYIN-TITLE?', 'ikinci\tsutun ? ?2J', 'son?satir'])

    def test_context_result_is_clean_before_printing(self):
        result = {'records': [{'source': 'notes/a' + OSC_TITLE + '\nsahte satir.md',
                               'text': 'bir\n' + OSC_CLIPBOARD + 'iki‮'}],
                  'hint': 'ipucu ' + OSC_TITLE}
        text = self.entry.human_result(result, 'context')
        self.assertEqual(leaked(text), [], repr(text))
        lines = text.splitlines()
        self.assertEqual(lines[0], 'notes/a?]0;BEYIN-TITLE? / sahte satir.md')
        self.assertEqual(lines[1:3], ['bir', '?]52;c;ZWNobyBQV05FRA==?iki?'])

    def test_ascii_text_replaces_controls(self):
        self.assertEqual(self.entry.ascii_text('a\x1b]0;x\x07b\x9b'), 'a?]0;x?b?')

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
        # A newline inside a path cannot forge a separate report line.
        self.assertFalse(any(line.startswith('  - sahte satir') for line in text.splitlines()), text)
        self.assertIn('Gorev]0;BEYIN-TITLE', text)


if __name__ == '__main__':
    unittest.main()
