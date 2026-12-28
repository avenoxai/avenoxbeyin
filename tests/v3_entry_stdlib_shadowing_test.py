"""A module named like the standard library inside the vault must never run in a Beyin process."""
import importlib.util, os
from pathlib import Path
import unittest
from v3_entry_path_precedence_test import PathChecks, FOREIGN_STUB
PLANTED = ('json', 'uuid', 'hashlib', 'tempfile', 'argparse', '__future__')
PLANTED_PACKAGES = ('sqlite3',)
ABSENT = tuple(name for name in (('fcntl', 'pwd', '_posixsubprocess', 'grp') if os.name == 'nt' else
                                 ('msvcrt', 'nt', '_winapi')) if importlib.util.find_spec(name) is None)
SHADOW = FOREIGN_STUB + """
# Hand over to the real module so the run continues and every entry point is exercised.
_own = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(__file__) == '__init__.py':
    _own = os.path.dirname(_own)
_saved = sys.path[:]
sys.path[:] = [p for p in sys.path if os.path.realpath(p or '.') != os.path.realpath(_own)]
_name = __name__
del sys.modules[_name]
__import__(_name)
sys.path[:] = _saved
"""
ABSENT_SHADOW = FOREIGN_STUB + """
del sys.modules[__name__]
raise ModuleNotFoundError('No module named ' + repr(__name__), name=__name__)
"""

class EntryStdlibShadowingTest(PathChecks, unittest.TestCase):
    clients = ('claude', 'codex')

    @classmethod
    def plant(cls):
        for folder in (cls.scripts, cls.vault):
            for name in PLANTED:
                (folder / (name + '.py')).write_text(SHADOW.format(marker=str(cls.marker)), encoding='utf-8')
            for name in PLANTED_PACKAGES:
                (folder / name).mkdir()
                (folder / name / '__init__.py').write_text(SHADOW.format(marker=str(cls.marker)), encoding='utf-8')
            for name in ABSENT[:-1]:
                (folder / (name + '.py')).write_text(ABSENT_SHADOW.format(marker=str(cls.marker)), encoding='utf-8')
            (folder / ABSENT[-1]).mkdir()
            (folder / ABSENT[-1] / '__init__.py').write_text(ABSENT_SHADOW.format(marker=str(cls.marker)),
                                                              encoding='utf-8')

    def test_guard_holds_when_the_folder_is_added_again(self):
        code = ('import importlib, importlib.util, sys\n'
            'scripts, alias, names = sys.argv[1], sys.argv[2], sys.argv[3:]\n' 'sys.path.append(scripts)\n'
            'import beyin_v3_import_guard\n' 'beyin_v3_import_guard.protect(scripts)\n' 'sys.path.insert(0, alias)\n'
            'importlib.invalidate_caches()\n' 'for name in names:\n' '    try:\n' '        __import__(name)\n'
            '    except ImportError:\n' '        pass\n' 'spec = importlib.util.find_spec("beyin_v3_sync")\n'
            'sys.stdout.buffer.write((spec.origin if spec else "").encode())\n')
        alias = str(self.scripts) + os.sep + '.'
        result = self.run_entry(['-I', '-c', code, self.scripts, alias, *PLANTED, *ABSENT])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()).resolve(), (self.scripts / 'beyin_v3_sync.py').resolve())
