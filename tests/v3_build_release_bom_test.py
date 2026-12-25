#!/usr/bin/env python3
"""Release builder reads UTF-8 BOM after-update.json files cleanly."""
from codecs import BOM_UTF8
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import build_v3_release


class BuildReleaseBomTest(unittest.TestCase):
    def test_build_reads_utf8_bom_after_update_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            steps = tmp_path / 'after-update.json'
            steps.write_bytes(BOM_UTF8 + json.dumps({'steps': [{'id': 'sample'}]}).encode('utf-8'))
            output = tmp_path / 'release.zip'
            real_is_file = Path.is_file
            real_read_text = Path.read_text

            def fake_is_file(path):
                if path == build_v3_release.ROOT / 'after-update.json':
                    return True
                return real_is_file(path)

            def fake_read_text(path, *args, **kwargs):
                if path == build_v3_release.ROOT / 'after-update.json':
                    return real_read_text(steps, *args, **kwargs)
                return real_read_text(path, *args, **kwargs)

            with patch.object(Path, 'is_file', fake_is_file), patch.object(Path, 'read_text', fake_read_text):
                result = build_v3_release.build(output, version='3.99.0')
            self.assertEqual(result['status'], 'built')
            with zipfile.ZipFile(output) as archive:
                manifest = json.loads(archive.read('manifest.json').decode('utf-8'))
            self.assertEqual(manifest['after_update_steps'], [{'id': 'sample'}])


if __name__ == '__main__':
    unittest.main()
