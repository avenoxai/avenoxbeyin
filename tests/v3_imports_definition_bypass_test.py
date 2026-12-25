"""Tests for trust-review definition and VCS directory detection bypasses in beyin_v3_imports."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_imports as imports  # noqa: E402


class ImportsDefinitionBypassTest(unittest.TestCase):
    def test_plugin_yaml_quoted_and_spaced_keys_are_detected(self):
        cases = [
            ('plugin.yaml', b'"hooks": []\n', 'hook_definition'),
            ('plugin.yaml', b"'hooks': []\n", 'hook_definition'),
            ('plugin.yml', b'hooks : []\n', 'hook_definition'),
            ('plugin.yaml', b'"provides_hooks": true\n', 'hook_definition'),
            ('plugin.yaml', b"'provides_hooks' : true\n", 'hook_definition'),
            ('plugin.yaml', b'"mcpServers": {}\n', 'mcp_definition'),
            ('plugin.yml', b"'mcpServers' : {}\n", 'mcp_definition'),
            ('plugin.yaml', b'mcpServers : {}\n', 'mcp_definition'),
            ('plugin.yaml', b'\thooks: []\n', 'hook_definition'),
            ('plugin.yaml', b'name: sample\ndescription: benign\n', None),
        ]
        for filename, content, expected in cases:
            with self.subTest(filename=filename, content=content):
                self.assertEqual(imports._definition(Path(filename), content), expected)

    def test_truncated_json_over_head_bytes_still_detects_keys(self):
        padding = 'a' * (imports.HEAD_BYTES + 200)
        for key, expected in (('mcpServers', 'mcp_definition'), ('hooks', 'hook_definition'),
                              ('provides_hooks', 'hook_definition')):
            # Key placed before trailing large field: present in head, but head JSON is truncated.
            raw_before = json.dumps({key: {}, 'padding': padding}).encode('utf-8')
            self.assertGreater(len(raw_before), imports.HEAD_BYTES)
            head_before = raw_before[:imports.HEAD_BYTES]
            with self.subTest(key_before_padding=key):
                self.assertEqual(imports._definition(Path('plugin.json'), head_before), expected)

    def test_review_flags_case_variant_vcs_directories(self):
        for name in ('.GIT', '.Git', '.HG', '.SVN'):
            with self.subTest(vcs=name), tempfile.TemporaryDirectory() as tmp:
                skill = Path(tmp) / 'ornek-skill'
                skill.mkdir()
                (skill / 'SKILL.md').write_text('---\nname: ornek-skill\ndescription: ok\n---\n', encoding='utf-8')
                (skill / name).mkdir()
                result = imports.review(skill)
                vcs_paths = {f['path'] for f in result['findings'] if f['code'] == 'vcs_directory'}
                self.assertIn(name, vcs_paths)


if __name__ == '__main__':
    unittest.main()
