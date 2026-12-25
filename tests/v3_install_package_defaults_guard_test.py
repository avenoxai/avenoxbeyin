"""Security tests for install_v3.package_defaults extracted release validation."""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
INSTALLER_PATH = ROOT / 'scripts/install_v3.py'
REAL_UPDATER_PATH = ROOT / 'template/.claude/scripts/beyin_v3_update.py'


def _load_installer():
    spec = importlib.util.spec_from_file_location('install_v3_pkg_guard_test', INSTALLER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_extracted_release(base):
    updater_bytes = REAL_UPDATER_PATH.read_bytes()
    files = {
        'scripts/install_v3.py': b'# install\n',
        'scripts/beyin_entry.py': b'# entry\n',
        'scripts/beyin_v3.py': b'# cli\n',
        'template/.claude/scripts/beyin_v3.py': b'# core\n',
        'template/.claude/scripts/beyin_v3_update.py': updater_bytes,
    }
    for rel, data in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    manifest = {
        'schema': 1,
        'version': '3.5.0',
        'min_python': '3.11',
        'runtime_schema': 1,
        'migrations': [],
        'files': {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()},
    }
    (base / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    return files, manifest


class InstallPackageDefaultsGuardTests(unittest.TestCase):
    def test_valid_extracted_release_passes(self):
        installer = _load_installer()
        with tempfile.TemporaryDirectory(prefix='avx-inst-pkg-') as tmp:
            base = Path(tmp)
            _write_extracted_release(base)
            with mock.patch.object(installer, 'ROOT', base):
                manifest = installer.package_defaults()
            self.assertEqual(manifest['version'], '3.5.0')

    def test_rejects_duplicate_json_keys_in_manifest(self):
        installer = _load_installer()
        with tempfile.TemporaryDirectory(prefix='avx-inst-dup-') as tmp:
            base = Path(tmp)
            _, manifest = _write_extracted_release(base)
            files_json = json.dumps(manifest['files'])
            raw = (
                '{"schema":1,"version":"3.5.0","min_python":"3.11","runtime_schema":1,'
                '"migrations":[],"files":' + files_json + ',"files":' + files_json + '}'
            )
            (base / 'manifest.json').write_text(raw, encoding='utf-8')
            with mock.patch.object(installer, 'ROOT', base):
                with self.assertRaises(ValueError):
                    installer.package_defaults()

    def test_rejects_symlinked_updater_before_exec(self):
        installer = _load_installer()
        with tempfile.TemporaryDirectory(prefix='avx-inst-sym-') as tmp:
            base = Path(tmp) / 'pkg'
            outside = Path(tmp) / 'outside'
            base.mkdir()
            outside.mkdir()
            canary = Path(tmp) / 'executed.marker'
            payload = (
                f'from pathlib import Path\n'
                f'Path({str(canary)!r}).write_text("pwned")\n'
            ).encode('utf-8')
            evil_updater = outside / 'beyin_v3_update.py'
            evil_updater.write_bytes(payload)
            _write_extracted_release(base)
            updater_path = base / 'template/.claude/scripts/beyin_v3_update.py'
            manifest_path = base / 'manifest.json'
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            manifest['files']['template/.claude/scripts/beyin_v3_update.py'] = hashlib.sha256(payload).hexdigest()
            manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
            updater_path.unlink()
            try:
                os.symlink(evil_updater, updater_path)
            except (OSError, NotImplementedError):
                self.skipTest('OS does not permit creating file symlinks')
            with mock.patch.object(installer, 'ROOT', base):
                with self.assertRaises(ValueError):
                    installer.package_defaults()
            self.assertFalse(canary.exists(), 'symlinked updater was executed before validation')

    def test_rejects_oversized_extracted_file_before_buffering(self):
        installer = _load_installer()
        with tempfile.TemporaryDirectory(prefix='avx-inst-big-') as tmp:
            base = Path(tmp)
            _write_extracted_release(base)
            big = base / 'scripts/beyin_v3.py'
            with big.open('wb') as handle:
                handle.seek(33 * 1024 * 1024)
                handle.write(b'x')
            with mock.patch.object(installer, 'ROOT', base):
                with self.assertRaisesRegex(ValueError, 'oversized|size'):
                    installer.package_defaults()

    def test_rejects_traversal_path_in_manifest_before_exec(self):
        installer = _load_installer()
        with tempfile.TemporaryDirectory(prefix='avx-inst-trav-') as tmp:
            base = Path(tmp)
            _write_extracted_release(base)
            manifest_path = base / 'manifest.json'
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            manifest['files']['..\\outside.py'] = '0' * 64
            manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
            with mock.patch.object(installer, 'ROOT', base):
                with self.assertRaises(ValueError):
                    installer.package_defaults()

    def test_rejects_directory_junction_scripts_before_exec(self):
        if os.name != 'nt':
            self.skipTest('NTFS junction test is Windows-only')
        installer = _load_installer()
        with tempfile.TemporaryDirectory(prefix='avx-inst-junc-') as tmp:
            root = Path(tmp)
            base = root / 'pkg'
            outside = root / 'outside_scripts'
            base.mkdir()
            outside.mkdir()
            canary = root / 'executed.marker'
            payload = (
                f'from pathlib import Path\n'
                f'Path({str(canary)!r}).write_text("EXECUTED")\n'
            ).encode('utf-8')
            (outside / 'beyin_v3.py').write_bytes(b'# core\n')
            (outside / 'beyin_v3_update.py').write_bytes(payload)
            (base / 'scripts').mkdir()
            for name in ('install_v3.py', 'beyin_entry.py', 'beyin_v3.py'):
                (base / 'scripts' / name).write_bytes(b'# stub\n')
            (base / 'template/.claude').mkdir(parents=True)
            subprocess.run(
                ['cmd', '/c', 'mklink', '/J', str(base / 'template/.claude/scripts'), str(outside)],
                check=True,
                capture_output=True,
            )
            files = {
                'scripts/install_v3.py': b'# stub\n',
                'scripts/beyin_entry.py': b'# stub\n',
                'scripts/beyin_v3.py': b'# stub\n',
                'template/.claude/scripts/beyin_v3.py': b'# core\n',
                'template/.claude/scripts/beyin_v3_update.py': payload,
            }
            manifest = {
                'schema': 1,
                'version': '3.5.0',
                'min_python': '3.11',
                'runtime_schema': 1,
                'migrations': [],
                'files': {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()},
            }
            (base / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            with mock.patch.object(installer, 'ROOT', base):
                with self.assertRaises(ValueError):
                    installer.package_defaults()
            self.assertFalse(canary.exists(), 'junction-redirected updater executed before validation')


if __name__ == '__main__':
    unittest.main()
