"""Local skill customizations and read-only diagnostics on an installed vault."""
import json
from pathlib import Path
import tempfile
import unittest

from v3_package_helpers import build_package, install, isolated_env, run_python, snapshot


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

    def test_additions_are_listed_by_name_and_survive_update_and_rollback(self):
        folder = self.vault / '.agents/skills-local'
        self.assertFalse(folder.exists())
        before = self.doctor()
        self.assertEqual(before['katman']['skill_ekleri'], [])
        folder.mkdir()
        (folder / 'beyin.md').write_bytes(b'local-only-canary\r\n')
        (folder / 'absent.md').write_bytes(b'orphan')
        (folder / 'ignore.txt').write_bytes(b'other file')
        (folder / 'directory.md').mkdir()
        report = self.doctor()
        self.assertEqual(report['katman']['skill_ekleri'],
                         [{'skill': 'absent', 'yetim': True}, {'skill': 'beyin', 'yetim': False}])
        self.assertEqual(report['status'], before['status'])
        self.assertEqual(report['katman']['degisen_yonetilen'], [])
        human = self.doctor('--human')
        self.assertIn('absent (beceri bulunamadı)', human)
        self.assertNotIn('local-only-canary', json.dumps(report) + human)

        package = build_package(self.vault.parent / 'candidate.zip', '3.0.1', self.env)
        for args, status in ((['update', '--package', package], 'updated'), (['rollback'], 'rolled_back')):
            done = run_python(self.vault / 'beyin.py', args, self.vault, self.env)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout)['status'], status)
            if status == 'updated':
                steps = json.loads(done.stdout)['after_update_steps']
                self.assertTrue(any('.agents/skills-local/' in step['text'] for step in steps))
            self.assertEqual((folder / 'beyin.md').read_bytes(), b'local-only-canary\r\n')
            files = json.loads((self.state / 'v3-install.json').read_bytes())['files']
            self.assertFalse(any(name.startswith('.agents/skills-local/') for name in files))

    def test_five_managed_skills_point_every_client_to_the_same_addition(self):
        for name in ('beyin', 'beyin-doktor', 'beyin-guncelle', 'beyin-kontrol', 'veri-cek'):
            for root in ('.agents', '.claude', '.kiro'):
                skill = self.vault / root / 'skills' / name / 'SKILL.md'
                body = skill.read_text(encoding='utf-8').split('\n---\n', 1)[1]
                paragraph = body.strip().split('\n\n')[1]
                self.assertIn(f'.agents/skills-local/{name}.md', paragraph)
                self.assertIn('güvenlik ve onay', paragraph)
        self.assertIn('.agents/skills-local/', (self.vault / 'AGENTS.md').read_text(encoding='utf-8'))

    def test_refused_update_names_every_file_and_the_next_step(self):
        names = ['.agents/skills/beyin-doktor/SKILL.md', '.kiro/skills/beyin-guncelle/SKILL.md']
        for name in names:
            path = self.vault / name
            path.write_bytes(path.read_bytes() + b'\nlocal paragraph\n')
        deleted = '.claude/skills/beyin/SKILL.md'
        (self.vault / deleted).unlink()
        package = build_package(self.vault.parent / 'candidate.zip', '3.0.1', self.env)
        before = snapshot(self.vault), snapshot(self.state)
        refused = run_python(self.vault / 'beyin.py', ['--json', 'update', '--package', package], self.vault, self.env)
        self.assertNotEqual(refused.returncode, 0)
        message = json.loads(refused.stderr)['message']
        # Older CLIs print this message as is, so the next step travels inside it.
        self.assertTrue(message.startswith('Reinstall conflict: managed file changed '), message)
        self.assertTrue(message.endswith('.agents/skills-local/<skill>.md so each listed file is back to its '
                                         'installed content, then run the update again'), message)
        human = run_python(self.vault / 'beyin.py', ['update', '--package', package, '--human'], self.vault, self.env)
        self.assertNotEqual(human.returncode, 0)
        text = human.stderr.decode('utf-8')
        self.assertTrue(text.startswith('Güncelleme durdu, kasada hiçbir dosya değişmedi.'), text)
        for name in names:
            self.assertIn('  - ' + name + ' (değişmiş)', text)
        self.assertIn('  - ' + deleted + ' (silinmiş)', text)
        self.assertIn('.agents/skills-local/<beceri-adı>.md', text)
        self.assertNotIn('Reinstall conflict', text)
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))
