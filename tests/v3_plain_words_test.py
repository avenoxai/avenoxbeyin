"""What a person reads: Turkish with its letters, a command this machine has, templates Obsidian can fill."""
import ast
import importlib.util
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
# Frequent words that are never spelled like this in Turkish, and are no command, key or file name here.
BARE = re.compile(r'(?<![\w/.-])(?:icin|degil|gecersiz|calistir\w*|bulunamadi|okunamadi|tamamlanamadi|olusturul\w*|'
                  r'degisti\w*|dosyasi\w*|klasoru\w*|surum\w*|guncelle(?:me|ndi|mek)\w*|baglam\w*|yalniz|hicbir|'
                  r'duzelt\w*|acik|kapali|sirada|bagli|varsayilan)(?![\w/-])')


def spoken_strings(path):
    """(line, text) of every string with a blank in it, without the docstrings."""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    silent = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    return [(node.lineno, node.value) for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and ' ' in node.value and id(node) not in silent]


def load(name):
    spec = importlib.util.spec_from_file_location('plain_words_' + name, ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PlainWordsTest(unittest.TestCase):
    def test_messages_keep_the_turkish_letters(self):
        for name in ('scripts/beyin_entry.py', 'scripts/beyin_v3.py', 'template/.claude/scripts/beyin_v3_human.py'):
            found = [(line, match.group()) for line, text in spoken_strings(ROOT / name)
                     for match in BARE.finditer(text)]
            self.assertEqual(found, [], name)

    def test_windows_without_the_launcher_is_told_python(self):
        for name in ('beyin_entry', 'beyin_v3', 'install_v3'):
            module = load(name)
            for found, expected in (('C:/Windows/py.exe', 'py -3'), (None, 'python')):
                windows = (patch.object(module.sys, 'platform', 'win32') if name == 'beyin_entry'
                           else patch.object(module.os, 'name', 'nt'))
                with windows, patch('shutil.which', lambda _name, found=found: found):
                    command = (module.person_python if name == 'install_v3' else module.python_command)()
                self.assertEqual(command, expected, name)

    def test_the_person_template_leaves_its_dates_to_obsidian(self):
        text = (ROOT / 'template/📋 Templates/Kisi.md').read_text(encoding='utf-8')
        self.assertEqual(re.findall(r'^(?:created|modified): (.*)$', text, re.M), ['"{{date:YYYY-MM-DD}}"'] * 2)
        self.assertNotRegex(text, r'\{\{[A-Z]')

    def test_the_guide_quotes_the_archive_message_as_it_is_printed(self):
        quoted = 'tam metin arşive yedeklendi'
        for path in ('template/.claude/scripts/beyin_v3_human.py', 'template/.claude/scripts/beyin_v3_rehber.py'):
            self.assertIn(quoted, (ROOT / path).read_text(encoding='utf-8'), path)


if __name__ == '__main__':
    unittest.main()
