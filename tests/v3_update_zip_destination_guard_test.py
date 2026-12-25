"""Security tests for beyin_v3_update.validate_package and _destination."""
import hashlib
import io
import json
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_update as updater


REQUIRED_FILES = {
    'scripts/install_v3.py': b'# install\n',
    'scripts/beyin_entry.py': b'# entry\n',
    'scripts/beyin_v3.py': b'# cli\n',
    'template/.claude/scripts/beyin_v3.py': b'# core\n',
    'template/.claude/scripts/beyin_v3_update.py': b'# update\n',
}


def _manifest_for(files, version='3.5.0'):
    return {
        'schema': 1,
        'version': version,
        'min_python': '3.11',
        'runtime_schema': 1,
        'migrations': [],
        'files': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }


def _build_zip(files=None, manifest_bytes=None, mutate_info=None, extra_entries=()):
    files = dict(REQUIRED_FILES if files is None else files)
    if manifest_bytes is None:
        manifest_bytes = json.dumps(_manifest_for(files)).encode('utf-8')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('manifest.json', manifest_bytes)
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            if mutate_info is not None:
                mutate_info(name, info)
            zf.writestr(info, data)
        for name, data, mutator in extra_entries:
            info = zipfile.ZipInfo(name)
            if mutator is not None:
                mutator(info)
            zf.writestr(info, data)
    buf.seek(0)
    return buf


class UpdateZipDestinationGuardTests(unittest.TestCase):
    def test_valid_package_with_zero_or_regular_external_attr_passes(self):
        manifest, files = updater.validate_package(_build_zip())
        self.assertEqual(manifest['version'], '3.5.0')
        self.assertEqual(set(files), set(REQUIRED_FILES))

        buf = _build_zip(mutate_info=lambda _n, info: setattr(info, 'external_attr', (stat.S_IFREG | 0o644) << 16))
        manifest2, _ = updater.validate_package(buf)
        self.assertEqual(manifest2['version'], '3.5.0')

    def test_rejects_non_regular_zip_member_types(self):
        for label, mode in (
            ('FIFO', stat.S_IFIFO | 0o644),
            ('DIR', stat.S_IFDIR | 0o755),
            ('CHAR', stat.S_IFCHR | 0o644),
            ('BLK', stat.S_IFBLK | 0o644),
            ('SOCK', stat.S_IFSOCK | 0o644),
            ('SYMLINK', stat.S_IFLNK | 0o777),
        ):
            with self.subTest(kind=label):
                buf = _build_zip(
                    mutate_info=lambda name, info, m=mode: (
                        setattr(info, 'external_attr', m << 16) if name == 'scripts/beyin_v3.py' else None
                    )
                )
                with self.assertRaisesRegex(ValueError, 'unsafe archive entry'):
                    updater.validate_package(buf)

    def test_rejects_encrypted_zip_entry(self):
        buf = _build_zip()
        # zipfile.writestr clears bit 0 on write; flip the general-purpose encryption bit
        # in the central directory header of scripts/beyin_v3.py to simulate an encrypted member.
        raw = bytearray(buf.getvalue())
        marker = b'PK\x01\x02'
        pos = raw.find(marker)
        found = False
        while pos != -1:
            name_len = int.from_bytes(raw[pos + 28:pos + 30], 'little')
            name = raw[pos + 46:pos + 46 + name_len].decode('utf-8', 'replace')
            if name == 'scripts/beyin_v3.py':
                flags = int.from_bytes(raw[pos + 8:pos + 10], 'little')
                raw[pos + 8:pos + 10] = (flags | 0x1).to_bytes(2, 'little')
                found = True
                break
            pos = raw.find(marker, pos + 4)
        self.assertTrue(found)
        with self.assertRaisesRegex(ValueError, 'unsafe archive entry'):
            updater.validate_package(io.BytesIO(bytes(raw)))

    def test_rejects_duplicate_json_keys_in_manifest(self):
        hashes = {name: hashlib.sha256(data).hexdigest() for name, data in REQUIRED_FILES.items()}
        raw = (
            '{"schema":1,"version":"3.5.0","min_python":"3.11","runtime_schema":1,'
            '"migrations":[],"files":' + json.dumps(hashes) + ',"files":' + json.dumps(hashes) + '}'
        ).encode('utf-8')
        with self.assertRaisesRegex(ValueError, 'duplicate|unsupported|invalid'):
            updater.validate_package(_build_zip(manifest_bytes=raw))

    def test_rejects_duplicate_json_keys_in_after_update(self):
        files = dict(REQUIRED_FILES)
        files['after-update.json'] = b'[{"id":"a","text":"one","text":"two"}]'
        with self.assertRaisesRegex(ValueError, 'after-update|duplicate'):
            updater.validate_package(_build_zip(files=files))

    def test_rejects_manifest_self_reference_in_files(self):
        files = dict(REQUIRED_FILES)
        manifest = _manifest_for(files)
        manifest['files']['manifest.json'] = hashlib.sha256(b'{}').hexdigest()
        raw = json.dumps(manifest).encode('utf-8')
        with self.assertRaisesRegex(ValueError, 'manifest|allowlist|checksum'):
            updater.validate_package(_build_zip(files=files, manifest_bytes=raw))

    def test_rejects_control_characters_in_archive_entry_name(self):
        buf = _build_zip(extra_entries=(('scripts/beyin_v3.py\n.txt', b'x', None),))
        with self.assertRaisesRegex(ValueError, 'unsafe archive entry|allowlist'):
            updater.validate_package(buf)

    def test_destination_rejects_invalid_scope_and_paths(self):
        with tempfile.TemporaryDirectory(prefix='avx-upd-dest-') as tmp:
            vault = Path(tmp) / 'vault'
            state = Path(tmp) / 'state'
            vault.mkdir()
            state.mkdir()

            self.assertEqual(
                updater._destination(vault, state, {'scope': 'vault', 'name': '.claude/scripts/a.py'}),
                vault / '.claude/scripts/a.py',
            )
            self.assertEqual(
                updater._destination(vault, state, {'scope': 'state', 'name': 'v3-install.json'}),
                state / 'v3-install.json',
            )

            bad_ops = (
                {'scope': 'other', 'name': 'x.txt'},
                {'scope': None, 'name': 'x.txt'},
                {'scope': 'vault', 'name': ''},
                {'scope': 'vault', 'name': None},
                {'scope': 'vault', 'name': '..\\outside.txt'},
                {'scope': 'vault', 'name': 'sub\\file.txt'},
                {'scope': 'vault', 'name': 'C:evil.txt'},
                {'scope': 'vault', 'name': 'a\x00b.txt'},
                {'scope': 'state', 'name': '.beyin-version', 'stamp_target': 'other.txt'},
                {'scope': 'vault', 'name': '.beyin-version', 'stamp_target': '../outside.txt'},
                {'scope': 'vault', 'name': '.beyin-version', 'stamp_target': 'sub\\other.txt'},
            )
            for op in bad_ops:
                with self.subTest(op=op):
                    with self.assertRaises(ValueError):
                        updater._destination(vault, state, op)


if __name__ == '__main__':
    unittest.main()
