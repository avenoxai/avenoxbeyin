"""Local skill customizations and read-only diagnostics on an installed vault."""
import json
from pathlib import Path
import tempfile
import unittest

from v3_package_helpers import install, isolated_env, run_python, snapshot


class CustomizationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def doctor(self, mode='--json'):
        before = snapshot(self.vault), snapshot(self.state)
        result = run_python(self.vault / 'beyin.py', ['doctor', mode], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))
        return json.loads(result.stdout) if mode == '--json' else result.stdout.decode('utf-8')

    def test_drift_lists_only_changes_to_managed_content(self):
        skill = '.claude/skills/beyin-doktor/SKILL.md'
        path = self.vault / skill
        crlf = path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
        path.write_bytes(crlf)
        router = self.vault / 'AGENTS.md'
        router.write_bytes(b'# My rules\r\n' + router.read_bytes().replace(b'\n', b'\r\n'))
        claude = self.vault / 'CLAUDE.md'
        claude.write_bytes(b'@./AGENTS.md\r\nMore user text\r\n')
        config = self.vault / '.codex/config.toml'
        config.write_bytes(config.read_bytes() + b'# user setting\n')
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])

        path.write_bytes(crlf + b'private-suffix-canary\r\n')
        deleted = '.agents/skills/beyin-guncelle/SKILL.md'
        (self.vault / deleted).unlink()
        router.write_bytes(router.read_bytes().replace(b'## V3 companion', b'## Edited companion'))
        claude.write_bytes(b'# removed managed import\n')
        report = self.doctor()
        rows = {row['path']: row for row in report['katman']['degisen_yonetilen']}
        self.assertEqual(set(rows), {skill, deleted, 'AGENTS.md', 'CLAUDE.md'})
        self.assertTrue(rows[skill]['yalniz_ek'])
        self.assertEqual(rows[skill]['reason'], 'content differs')
        self.assertIn('.agents/skills-local/beyin-doktor.md', rows[skill]['hint'])
        self.assertEqual(rows[deleted]['reason'], 'deleted')
        self.assertFalse(any(rows[name].get('yalniz_ek') for name in (deleted, 'AGENTS.md', 'CLAUDE.md')))
        self.assertEqual(report['status'], 'needs_attention')
        human = self.doctor('--human')
        self.assertIn(skill, human)
        self.assertIn(rows[skill]['hint'], human)
        self.assertNotIn('private-suffix-canary', json.dumps(report) + human)

    def test_hash_only_record_and_pending_exclusion(self):
        path = self.vault / '.agents/skills/beyin/SKILL.md'
        path.write_bytes(path.read_bytes() + b'local edit\n')
        (self.vault / '.beyin-exclusions.json').write_text('["skills/beyin"]', encoding='utf-8')
        name = '.claude/skills/beyin-doktor/SKILL.md'
        path = self.vault / name
        path.write_bytes(path.read_bytes() + b'local edit\n')
        manifest = self.state / 'v3-install.json'
        data = json.loads(manifest.read_bytes())
        del data['files'][name]['installed_content']
        manifest.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'],
                         [{'path': name, 'reason': 'content differs'}])
