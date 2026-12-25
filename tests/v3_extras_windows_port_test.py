"""On Windows SO_REUSEADDR lets a second server take a port in use, so the page may come from the other one."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class PortTest(unittest.TestCase):
    def reuse(self, relative, name, system):
        path = ROOT / relative
        spec = importlib.util.spec_from_file_location('port_' + path.stem, path)
        module = importlib.util.module_from_spec(spec)
        # No __pycache__ in the package folders: other tests compare them file by file.
        with patch.object(sys, 'path', [str(path.parent), *sys.path]), patch.object(sys, 'dont_write_bytecode', True):
            spec.loader.exec_module(module)
        source = path.read_text(encoding='utf-8')
        # Evaluate the class attribute as each system would see it, without starting a Windows server.
        line = next(line for line in source[source.index('class ' + name):].splitlines() if 'allow_reuse_address' in line)
        with patch.object(os, 'name', system):
            wanted = eval(line.split('=', 1)[1], {'os': os})
        return module, wanted

    def test_no_second_server_on_a_used_port(self):
        for relative, name in (('extras/threejs-motoru/arac/sunucu.py', 'Sunucu'),
                               ('extras/kullanim-paneli/panel.py', 'PanelServer')):
            with self.subTest(server=name):
                module, windows = self.reuse(relative, name, 'nt')
                self.assertFalse(windows)
                self.assertEqual(getattr(module, name).allow_reuse_address, os.name != 'nt')

    def test_the_static_server_refuses_a_port_in_use(self):
        module, _ = self.reuse('extras/threejs-motoru/arac/sunucu.py', 'Sunucu', 'posix')
        with tempfile.TemporaryDirectory() as tmp:
            first = module.sunucu_kur(tmp, 0)
            self.addCleanup(first.server_close)
            self.assertIsInstance(first, module.Sunucu)
            with self.assertRaises(OSError):
                module.sunucu_kur(tmp, first.server_address[1]).server_close()


if __name__ == '__main__':
    unittest.main()
