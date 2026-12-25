"""Tests for UTF-8 BOM handling in plugin.yaml / plugin.yml definition checks."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "template" / ".claude" / "scripts"))

import beyin_v3_imports as imports


class ImportsPluginYamlBomTest(unittest.TestCase):
    def _make_skill(self, root: Path, filename: str, content: bytes) -> Path:
        skill = root / "sample-skill"
        skill.mkdir()
        (skill / "SKILL.md").write_text(
            "---\nname: sample-skill\ndescription: sample skill\n---\n\nBody.\n",
            encoding="utf-8",
        )
        (skill / filename).write_bytes(content)
        return skill

    def test_bom_plugin_yaml_hooks_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = self._make_skill(Path(tmp), "plugin.yaml", b"\xef\xbb\xbfhooks:\n  - cmd: echo hi\n")
            report = imports.review(skill)
            codes = {(item["code"], item["path"]) for item in report["findings"]}
            self.assertIn(("hook_definition", "plugin.yaml"), codes)

    def test_bom_plugin_yml_provides_hooks_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = self._make_skill(Path(tmp), "plugin.yml", b"\xef\xbb\xbfprovides_hooks: true\n")
            report = imports.review(skill)
            codes = {(item["code"], item["path"]) for item in report["findings"]}
            self.assertIn(("hook_definition", "plugin.yml"), codes)

    def test_bom_plugin_yaml_mcp_servers_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = self._make_skill(Path(tmp), "plugin.yaml", b"\xef\xbb\xbfmcpServers:\n  demo: {}\n")
            report = imports.review(skill)
            codes = {(item["code"], item["path"]) for item in report["findings"]}
            self.assertIn(("mcp_definition", "plugin.yaml"), codes)

    def test_bom_plugin_yaml_plain_metadata_stays_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = self._make_skill(Path(tmp), "plugin.yaml", b"\xef\xbb\xbfname: sample-skill\nversion: 1.0\n")
            report = imports.review(skill)
            codes = {item["code"] for item in report["findings"]}
            self.assertNotIn("hook_definition", codes)
            self.assertNotIn("mcp_definition", codes)

    def test_a_quoted_hook_key_is_reported(self):
        for row in (b'"hooks":\n', b"'provides_hooks': [x]\n", b'hooks :\n'):
            with self.subTest(row=row):
                self.assertEqual(imports._definition(Path('plugin.yaml'), b'name: x\n' + row), 'hook_definition')
        self.assertIsNone(imports._definition(Path('plugin.yaml'), b'name: x\ndescription: "hooks: none"\n'))


if __name__ == "__main__":
    unittest.main()
