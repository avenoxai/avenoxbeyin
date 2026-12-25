"""Local skill customizations and read-only diagnostics on an installed vault."""
import base64
import hashlib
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

    def test_doctor_hint_names_the_lines_to_move_and_following_it_clears_the_drift(self):
        appended = '.kiro/skills/beyin/SKILL.md'
        blank = '.claude/skills/veri-cek/SKILL.md'
        clean = {name: (self.vault / name).read_bytes() for name in (appended, blank)}
        (self.vault / appended).write_bytes(clean[appended].replace(b'\n', b'\r\n') + b'\r\n## Yerel\r\nkasa kurali\r\n')
        (self.vault / blank).write_bytes(clean[blank] + b'\n\n')
        rows = {row['path']: row for row in self.doctor()['katman']['degisen_yonetilen']}
        kept = {name: clean[name].count(b'\n') for name in clean}
        self.assertEqual(rows[appended]['hint'],
                         f'İlk {kept[appended]} satırdan sonrasını .agents/skills-local/beyin.md dosyasına taşıyın; '
                         f'bu dosyada yalnız ilk {kept[appended]} satır kalsın.')
        self.assertEqual(rows[blank]['hint'], f'Sona yalnız boş satır eklenmiş; ilk {kept[blank]} satırdan sonrasını silin.')
        for name in clean:
            # Follow the hint literally: keep the first N lines, line endings as they are.
            lines = (self.vault / name).read_bytes().splitlines(keepends=True)
            (self.vault / name).write_bytes(b''.join(lines[:kept[name]]))
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])

    def test_an_unreadable_shared_file_is_refused_in_turkish(self):
        package = build_package(self.vault.parent / 'candidate.zip', '3.0.1', self.env)
        for name, damage, said in (
                ('AGENTS.md', lambda raw: 'Işığı aç\n'.encode('cp1254') + raw, 'AGENTS.md UTF-8 olarak kaydedilmemiş'),
                ('.claude/settings.local.json', lambda raw: raw.rstrip().rstrip(b'}') + b',}',
                 '.claude/settings.local.json geçerli JSON değil')):
            with self.subTest(name=name):
                path = self.vault / name
                kept = path.read_bytes()
                path.write_bytes(damage(kept))
                before = snapshot(self.vault), snapshot(self.state)
                refused = run_python(self.vault / 'beyin.py', ['update', '--package', package, '--human'],
                                     self.vault, self.env)
                self.assertNotEqual(refused.returncode, 0)
                text = refused.stderr.decode('utf-8')
                self.assertTrue(text.startswith('Güncelleme durdu: ' + said), text)
                self.assertIn('Beyin bu dosyayı değiştirmedi', text)
                self.assertNotIn('was not changed', text)
                self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))
                path.write_bytes(kept)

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
        self.assertIn('Silinmiş dosyaları geri getirmek için resmi paketin kurucusunu', text)
        self.assertIn('.agents/skills-local/<beceri-adı>.md', text)
        self.assertNotIn('Reinstall conflict', text)
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))

    def test_claude_md_with_utf8_bom_import_is_not_reported_as_drift(self):
        claude = self.vault / 'CLAUDE.md'
        claude.write_bytes(b'\xef\xbb\xbf@AGENTS.md\r\n')
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])

        package = build_package(self.vault.parent / 'bom-update.zip', '9.9.9', self.env)
        updated = run_python(self.vault / 'beyin.py', ['--json', 'update', '--package', package], self.vault, self.env)
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertEqual(json.loads(updated.stdout)['status'], 'updated')
        self.assertNotIn('<!-- beyin-v3:start -->', claude.read_text(encoding='utf-8'))

        claude.write_bytes(b'\xef\xbb\xbf@./AGENTS.md\r\nYerel not\r\n')
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])

        for bad in (
            b'\xef\xbb\xbf\xef\xbb\xbf@AGENTS.md\n',
            b'# Yerel\n\xef\xbb\xbf@AGENTS.md\n',
            b'\xef\xbb\xbf# removed import\n',
        ):
            with self.subTest(payload=bad):
                claude.write_bytes(bad)
                rows = {row['path']: row for row in self.doctor()['katman']['degisen_yonetilen']}
                self.assertEqual(rows.get('CLAUDE.md', {}).get('reason'), 'content differs')

    def test_claude_md_bom_import_removal_after_update_is_reported_and_refused(self):
        pkg_one = build_package(self.vault.parent / 'bom-seq-1.zip', '9.9.9', self.env)
        pkg_two = build_package(self.vault.parent / 'bom-seq-2.zip', '9.9.10', self.env)
        cases = [
            ('bom_dot_slash', b'\xef\xbb\xbf@./AGENTS.md\r\n', b'\xef\xbb\xbf@./AGENTS.md\n', b'\xef\xbb\xbf\r\n'),
            ('bom_local_para', b'\xef\xbb\xbf@AGENTS.md\r\nYerel paragraf\r\n',
             b'\xef\xbb\xbf@AGENTS.md\nYerel paragraf\n', b'\xef\xbb\xbfYerel paragraf\r\n'),
        ]
        for label, initial_bytes, expected_installed, removed_bytes in cases:
            with self.subTest(case=label):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                root = Path(tmp.name).resolve()
                vault, state = root / 'vault', root / 'state'
                vault.mkdir()
                env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
                self.assertEqual(install(vault, state, env).returncode, 0)
                claude = vault / 'CLAUDE.md'
                claude.write_bytes(initial_bytes)

                upd1 = run_python(vault / 'beyin.py', ['--json', 'update', '--package', pkg_one], vault, env)
                self.assertEqual(upd1.returncode, 0, upd1.stderr)
                self.assertEqual(json.loads(upd1.stdout)['status'], 'updated')

                manifest = json.loads((state / 'v3-install.json').read_text(encoding='utf-8'))
                recorded = base64.b64decode(manifest['files']['CLAUDE.md']['installed_content'])
                self.assertEqual(recorded, expected_installed)

                claude.write_bytes(removed_bytes)
                doc = run_python(vault / 'beyin.py', ['doctor', '--json'], vault, env)
                self.assertEqual(doc.returncode, 0, doc.stderr)
                rows = {row['path']: row for row in json.loads(doc.stdout)['katman']['degisen_yonetilen']}
                self.assertEqual(rows.get('CLAUDE.md', {}).get('reason'), 'content differs')

                before = snapshot(vault), snapshot(state)
                upd2 = run_python(vault / 'beyin.py', ['--json', 'update', '--package', pkg_two], vault, env)
                self.assertNotEqual(upd2.returncode, 0)
                self.assertIn('CLAUDE.md', upd2.stderr.decode('utf-8'))
                self.assertEqual(before, (snapshot(vault), snapshot(state)))

    def test_claude_md_non_bom_import_removal_keeps_previous_behavior(self):
        claude = self.vault / 'CLAUDE.md'
        local = b'# Local rules\n'
        claude.write_bytes(local + b'@./AGENTS.md\n')
        saved = install(self.vault, self.state, self.env)
        self.assertEqual(saved.returncode, 0, saved.stderr)

        claude.write_bytes(local)
        self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])
        reinstalled = install(self.vault, self.state, self.env)
        self.assertEqual(reinstalled.returncode, 0, reinstalled.stderr)
        self.assertTrue(claude.read_bytes().startswith(local))

    def test_claude_md_current_import_and_exclusion_bypass_invalid_baseline(self):
        manifest_path = self.state / 'v3-install.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        baseline = b'\xff'
        manifest['files']['CLAUDE.md'].update(
            installed_hash=hashlib.sha256(baseline).hexdigest(),
            installed_content=base64.b64encode(baseline).decode('ascii'),
        )
        manifest_path.write_text(json.dumps(manifest), encoding='utf-8', newline='\n')

        claude = self.vault / 'CLAUDE.md'
        with self.subTest('current import'):
            claude.write_bytes(b'@AGENTS.md\nLocal rules\n')
            self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])
        with self.subTest('agents_block exclusion'):
            claude.write_bytes(b'Local rules\n')
            (self.vault / '.beyin-exclusions.json').write_text('["agents_block"]', encoding='utf-8')
            self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])

    def test_claude_md_recorded_bom_import_survives_mixed_line_endings(self):
        claude = self.vault / 'CLAUDE.md'
        bom = b'\xef\xbb\xbf'
        claude.write_bytes(bom + b'@./AGENTS.md\nLocal rules\n')
        recorded = install(self.vault, self.state, self.env)
        self.assertEqual(recorded.returncode, 0, recorded.stderr)

        for prefix in (bom, b''):
            with self.subTest(bom=bool(prefix)):
                claude.write_bytes(prefix + b'@./AGENTS.md\rLocal rules\r\nMore rules\n')
                self.assertEqual(self.doctor()['katman']['degisen_yonetilen'], [])

        package = build_package(self.vault.parent / 'mixed-line-endings.zip', '9.9.9', self.env)
        updated = run_python(self.vault / 'beyin.py', ['update', '--package', package], self.vault, self.env)
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertEqual(claude.read_bytes(), b'@./AGENTS.md\nLocal rules\nMore rules\n')
