"""Regression tests for UTF-8 BOM in AGENTS.md / CLAUDE.md during agents_block exclusion and upgrade."""
import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import install_v3 as installer  # noqa: E402


class AgentsBomInstallTest(unittest.TestCase):
    def test_excluding_agents_block_removes_bom_only_installed_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            installer.install(vault, state)
            for name in ('AGENTS.md', 'CLAUDE.md'):
                path = vault / name
                path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())

            result = installer.install(vault, state, exclude_components=('agents_block',))
            self.assertFalse((vault / 'AGENTS.md').exists(), 'BOM-only AGENTS.md should be removed')
            self.assertFalse((vault / 'CLAUDE.md').exists(), 'BOM-prefixed @AGENTS.md CLAUDE.md should be removed')
            self.assertIn('AGENTS.md', result['removed'])
            self.assertIn('CLAUDE.md', result['removed'])

    def test_reinstall_migrates_bom_prefixed_block_only_claude_md_to_import(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            installer.install(vault, state)
            agents_bytes = (vault / 'AGENTS.md').read_bytes()
            (vault / 'CLAUDE.md').write_bytes(b'\xef\xbb\xbf' + agents_bytes)
            mf_path = state / 'v3-install.json'
            mf = json.loads(mf_path.read_text(encoding='utf-8'))
            mf['files']['CLAUDE.md'] = {
                'original': None,
                'installed_hash': hashlib.sha256(agents_bytes).hexdigest(),
                'installed_content': base64.b64encode(agents_bytes).decode(),
            }
            mf_path.write_text(json.dumps(mf), encoding='utf-8')

            installer.install(vault, state)
            self.assertEqual((vault / 'CLAUDE.md').read_bytes(), b'@AGENTS.md\n')

    def test_negative_control_bom_file_with_user_text_is_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            installer.install(vault, state)
            agents = vault / 'AGENTS.md'
            agents.write_bytes(b'\xef\xbb\xbf' + agents.read_bytes() + b'\n# Kendi kuralim\n')
            claude = vault / 'CLAUDE.md'
            claude.write_bytes(b'\xef\xbb\xbf@AGENTS.md\n\nKendi notum.\n')

            installer.install(vault, state, exclude_components=('agents_block',))
            self.assertTrue(agents.exists())
            self.assertIn('# Kendi kuralim', agents.read_text(encoding='utf-8-sig'))
            self.assertTrue(claude.exists())
            self.assertIn('Kendi notum.', claude.read_text(encoding='utf-8-sig'))


if __name__ == '__main__':
    unittest.main()
