"""Offline OpenBot client, workspace bridge, receipt compatibility, and package contracts."""
from contextlib import closing
from unittest.mock import patch
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import ScratchDirectory, build_package, isolated_env, snapshot

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as runtime  # noqa: E402
import beyin_v3_bridge as bridge  # noqa: E402
import beyin_v3_openbot as openbot  # noqa: E402
from beyin_v3_sync import SyncEngine, parse  # noqa: E402
from beyin_v3_update import allowed as updater_allowed, validate_package  # noqa: E402

RELEASED_3_12_RECEIPT_HARNESSES = ('codex', 'claude', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'manual')


def _create_openbot_db(db_path: Path, agents: list[dict]) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            # Mirrors the projection_agents schema shipped by OpenBot 0.81.x.
            'CREATE TABLE projection_agents (agent_id TEXT PRIMARY KEY, thread_id TEXT, model TEXT NOT NULL, '
            'updated_at TEXT, sort_order INTEGER NOT NULL, '
            'agent_json TEXT NOT NULL CHECK(json_valid(agent_json)), last_event_sequence INTEGER NOT NULL)'
        )
        for row in agents:
            conn.execute(
                'INSERT INTO projection_agents VALUES (?, ?, ?, ?, 0, ?, 1)',
                (row['id'], 'thread-' + row['id'], 'test-model', '2026-11-28T12:00:00Z', json.dumps(row)),
            )
        conn.commit()


class OpenBotClientContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-openbot-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'Beyin Ölçüm Vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.home = self.root / 'home'
        self.env = isolated_env(self.home)
        self.workspace = self.root / 'OpenBot' / 'Agents' / 'ornek-ajan'
        self.workspace.mkdir(parents=True)

    def _install_vault(self, vault=None, state=None):
        vault, state = vault or self.vault, state or self.state
        res = install_here(vault, state, self.env, repeated=False)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        (vault / 'notes').mkdir(exist_ok=True)
        (vault / 'notes/karar.md').write_text('# Karar\n\nAçık kaynak OpenBot entegrasyonu.\n', encoding='utf-8')
        return vault / 'beyin.py'

    def _beyin(self, *args, vault=None):
        return beyin_here(vault or self.vault, self.env, *args)

    def test_openbot_is_registered_and_cli_enforces_privacy(self):
        self.assertIn('openbot', runtime.HARNESSES)
        self.assertIn('openbot', runtime.RECEIPT_CLIENTS)
        self._install_vault()
        (self.vault / 'notes/gizli.md').write_text(
            '---\nvisibility: private\n---\n# Gizli\nOPENBOT_PRIVATE_CANARY kaynak.\n', encoding='utf-8')
        res = self._beyin('context', 'kaynak', '--harness', 'openbot')
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        self.assertNotIn(b'OPENBOT_PRIVATE_CANARY', res.stdout)
        self.assertNotIn(b'notes/gizli.md', res.stdout)

        ok = self._beyin('context', 'OpenBot', '--harness', 'openbot')
        self.assertEqual(ok.returncode, 0, ok.stderr.decode('utf-8', errors='replace'))
        data = json.loads(ok.stdout)
        self.assertEqual([r['source'] for r in data['records']], ['notes/karar.md'])

    def test_openbot_receipt_writes_backward_compatible_frontmatter(self):
        self._install_vault()
        args = ('receipt', '--harness', 'openbot', '--event-id', 'ob-evt-1',
                '--summary', 'OpenBot işi tamamlandı.', '--ref', 'notes/karar.md')
        for _ in range(2):
            res = self._beyin(*args)
            self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        sources = list((self.vault / 'receipts').glob('*.md'))
        self.assertEqual(len(sources), 1)
        metadata, _ = parse(sources[0].read_text(encoding='utf-8'))
        self.assertEqual(metadata['harness'], 'manual')
        self.assertEqual(metadata['client'], 'openbot')
        self.assertIn(metadata['harness'], RELEASED_3_12_RECEIPT_HARNESSES)

        before = sources[0].read_bytes()
        sync = self._beyin('sync')
        self.assertEqual(sync.returncode, 0, sync.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(json.loads(sync.stdout)['status'], 'succeeded')
        self.assertEqual(sources[0].read_bytes(), before)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT payload FROM receipts WHERE id=?', ('ob-evt-1',)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(json.loads(row[0])['harness'], 'openbot')

        old_state = self.root / 'old-state'
        with patch('beyin_v3_sync.RECEIPT_CLIENTS', ('pi', 'dsh')):
            self.assertEqual(SyncEngine(self.vault, old_state).sync()['status'], 'succeeded')
        with closing(sqlite3.connect(old_state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT payload FROM receipts WHERE id=?', ('ob-evt-1',)).fetchone()
        self.assertEqual(json.loads(row[0])['harness'], 'manual')
        self.assertEqual(sources[0].read_bytes(), before)

    def test_openbot_bridge_print_config_install_idempotency_and_uninstall(self):
        self._install_vault()
        agents_md = self.workspace / 'AGENTS.md'
        agents_md.write_text('# Örnek Ajan\nKişisel ajan kuralı korunmalı.\n', encoding='utf-8')
        user_skill = self.workspace / '.agents/skills/user-custom/SKILL.md'
        user_skill.parent.mkdir(parents=True)
        user_skill.write_text('---\nname: user-custom\ndescription: keep me\n---\nUser skill\n', encoding='utf-8')

        before_print = snapshot(self.workspace)
        printed = self._beyin('bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--print-config')
        self.assertEqual(printed.returncode, 0, printed.stderr.decode('utf-8', errors='replace'))
        plan = json.loads(printed.stdout)
        self.assertEqual(plan['harness'], 'openbot')
        self.assertEqual(plan['backup_files'], [str(self.workspace / 'AGENTS.md.bak')])
        self.assertTrue(any('full copy' in warning for warning in plan['warnings']))
        self.assertIn(str(agents_md), plan['files'])
        self.assertIn(str(self.workspace / '.agents/skills/beyin-v3/SKILL.md'), plan['files'])
        self.assertIn(str(self.workspace / '.claude/skills/beyin-v3/SKILL.md'), plan['files'])
        self.assertEqual(snapshot(self.workspace), before_print)

        installed = self._beyin('bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--install', '--human')
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        human_out = installed.stdout.decode('utf-8')
        self.assertIn('OpenBot çalışma alanı köprüsü kuruldu', human_out)
        self.assertIn(str(self.workspace / 'AGENTS.md.bak'), human_out)
        self.assertTrue((self.workspace / 'AGENTS.md.bak').is_file())
        self.assertNotIn('Kişisel ajan kuralı', printed.stdout.decode())
        md_text = agents_md.read_text(encoding='utf-8')
        self.assertIn(openbot.OPENBOT_START, md_text)
        self.assertIn('Kişisel ajan kuralı korunmalı.', md_text)
        self.assertIn('--harness openbot', md_text)
        self.assertTrue((self.workspace / '.agents/skills/beyin-v3/SKILL.md').is_file())
        self.assertTrue((self.workspace / '.claude/skills/beyin-v3/SKILL.md').is_file())

        # Re-installing unchanged workspace is idempotent (no second backup).
        unchanged = self._beyin('bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--print-config')
        self.assertEqual(unchanged.returncode, 0, unchanged.stderr)
        self.assertEqual(json.loads(unchanged.stdout)['backup_files'], [])
        reinstalled = self._beyin('bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--install')
        self.assertEqual(reinstalled.returncode, 0, reinstalled.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(json.loads(reinstalled.stdout)['backup_files'], [])
        self.assertFalse((self.workspace / 'AGENTS.md.bak.1').exists())

        # Uninstall without --project-root must fail clearly.
        bad_un = self._beyin('bridge', '--harness', 'openbot', '--uninstall')
        self.assertNotEqual(bad_un.returncode, 0)

        uninstalled = self._beyin('bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--uninstall')
        self.assertEqual(uninstalled.returncode, 0, uninstalled.stderr.decode('utf-8', errors='replace'))
        un_data = json.loads(uninstalled.stdout)
        self.assertEqual(un_data['status'], 'uninstalled')
        self.assertEqual(un_data['removed_count'], 3)
        self.assertEqual(un_data['backup_files'], [str(self.workspace / 'AGENTS.md.bak.1')])
        self.assertEqual((self.workspace / 'AGENTS.md.bak.1').read_text(encoding='utf-8'), md_text)
        md_after = agents_md.read_text(encoding='utf-8')
        self.assertNotIn(openbot.OPENBOT_START, md_after)
        self.assertIn('Kişisel ajan kuralı korunmalı.', md_after)
        self.assertFalse((self.workspace / '.agents/skills/beyin-v3/SKILL.md').exists())
        self.assertFalse((self.workspace / '.claude/skills/beyin-v3/SKILL.md').exists())
        self.assertTrue(user_skill.is_file())

    def test_openbot_uninstall_deletes_empty_agents_md_only_when_no_user_text_remains(self):
        self._install_vault()
        openbot.install_openbot_bridge(self.vault, self.state, [self.workspace])
        self.assertTrue((self.workspace / 'AGENTS.md').is_file())
        openbot.uninstall_openbot_bridge([self.workspace], vault=self.vault)
        self.assertFalse((self.workspace / 'AGENTS.md').exists())

    def test_openbot_preserves_unowned_skills_refuses_vault_and_symlinks(self):
        self._install_vault()
        # Refuses installing inside the Beyin vault itself.
        with self.assertRaises(ValueError):
            bridge.install_bridge(self.vault, self.state, 'openbot', [self.vault])

        # Unowned existing beyin-v3 skill must block install cleanly with zero writes.
        unowned = self.workspace / '.agents/skills/beyin-v3/SKILL.md'
        unowned.parent.mkdir(parents=True)
        unowned.write_text('# User-owned custom skill\n', encoding='utf-8')
        before = snapshot(self.workspace)
        with self.assertRaises(ValueError):
            bridge.install_bridge(self.vault, self.state, 'openbot', [self.workspace])
        self.assertEqual(snapshot(self.workspace), before)

        # Remove unowned marker file and test symlink refusal if OS permits symlinks.
        unowned.unlink()
        link = self.workspace / 'AGENTS.md'
        target = self.root / 'outside.md'
        target.write_text('outside', encoding='utf-8')
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest('Symlinks unsupported in this environment')
        with self.assertRaises(ValueError):
            bridge.install_bridge(self.vault, self.state, 'openbot', [self.workspace])
        self.assertEqual(target.read_text(encoding='utf-8'), 'outside')

    def test_readonly_openbot_db_inspection_diagnostics_and_no_pii_leak(self):
        self._install_vault()
        ws_claude = self.root / 'OpenBot/Agents/claude-restricted'
        ws_opencode = self.root / 'OpenBot/Agents/opencode-full'
        ws_claude.mkdir(parents=True)
        ws_opencode.mkdir(parents=True)
        db_path = self.root / 'openbot.db'
        _create_openbot_db(db_path, [
            {
                'id': 'agent-claude',
                'name': 'SECRET_AGENT_NAME',
                'description': 'SECRET_DESCRIPTION_CANARY',
                'preview': 'SECRET_PREVIEW_CANARY',
                'provider': 'claude',
                'access': 'workspace',
                'memory': True,
                'additionalFolders': [],
                'workspacePath': str(ws_claude),
            },
            {
                'id': 'agent-opencode',
                'name': 'OpencodeAgent',
                'description': 'ANOTHER_SECRET_CANARY',
                'provider': 'opencode',
                'access': 'full',
                'memory': False,
                'additionalFolders': [str(self.vault)],
                'workspacePath': str(ws_opencode),
            },
        ])
        db_before = db_path.read_bytes()

        res = self._beyin(
            'bridge', '--harness', 'openbot', '--project-root', str(ws_claude), '--project-root', str(ws_opencode),
            '--openbot-db', str(db_path), '--install',
        )
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(db_path.read_bytes(), db_before, 'openbot.db must remain untouched')
        payload = json.loads(res.stdout)
        serialized = res.stdout.decode('utf-8')
        for secret in ('SECRET_AGENT_NAME', 'SECRET_DESCRIPTION_CANARY', 'SECRET_PREVIEW_CANARY', 'ANOTHER_SECRET_CANARY'):
            self.assertNotIn(secret, serialized)
        warnings_text = '\n'.join(payload['warnings'])
        self.assertIn('allowManagedHooksOnly', warnings_text)
        self.assertIn('Use my Claude Code setup', warnings_text)
        self.assertIn('built-in agent memory', warnings_text)
        self.assertIn('Additional folders', warnings_text)
        cmds_text = '\n'.join(payload['recommended_commands'])
        self.assertIn(('py -3' if os.name == 'nt' else 'python3') + ' "<vault>/beyin.py" bridge --harness claude', cmds_text)
        self.assertIn('bridge --harness opencode', cmds_text)

        # Corrupt or symlink openbot.db degrades safely without blocking install.
        bad_db = self.root / 'bad-openbot.db'
        bad_db.write_text('not a sqlite db', encoding='utf-8')
        inspected = openbot.inspect_workspace(ws_claude, vault=self.vault, openbot_db=bad_db)
        self.assertEqual(inspected['db_status'], 'unavailable')

    def test_managed_frame_round_trips_user_bytes_and_plan_is_private(self):
        agents = self.workspace / 'AGENTS.md'
        for original in (b'', b'  \r\n', b'\xef\xbb\xbf# Header\r\nfixture-line  \r\n\r\n', b'fixture-line \xff'):
            with self.subTest(original=original):
                agents.write_bytes(original)
                plan = openbot.plan_openbot_bridge(self.vault, [self.workspace])
                self.assertNotIn('fixture-line', json.dumps(plan))
                openbot.install_openbot_bridge(self.vault, self.state, [self.workspace])
                installed = agents.read_bytes()
                self.assertTrue(installed.startswith(original))
                for path in plan['files']:
                    self.assertNotIn(os.fsencode(self.vault), Path(path).read_bytes())
                    self.assertNotIn(os.fsencode(self.workspace), Path(path).read_bytes())
                suffix = b'\r\nextra line  \r\n' if original else b''
                agents.write_bytes(installed + suffix)
                openbot.uninstall_openbot_bridge([self.workspace], vault=self.vault)
                self.assertEqual(agents.read_bytes(), original + suffix)

    def test_uninstall_keeps_a_rule_added_below_the_block_on_its_own_line(self):
        agents = self.workspace / 'AGENTS.md'
        for original, added, expected in (('- Eski kural.', '- Yeni kural.\n', '- Eski kural.\n- Yeni kural.\n'),
                                          ('- Eski kural.', '\n- Yeni kural.', '- Eski kural.\n- Yeni kural.'),
                                          ('- Eski kural.\n', '- Yeni kural.', '- Eski kural.\n- Yeni kural.'),
                                          ('- Eski kural.', '', '- Eski kural.'), ('', '- Yeni kural.', '- Yeni kural.')):
            for eol in (b'\n', b'\r\n'):
                with self.subTest(original=original, added=added, eol=eol):
                    agents.write_text(original, encoding='utf-8', newline='')
                    openbot.install_openbot_bridge(self.vault, self.state, [self.workspace])
                    agents.write_bytes((agents.read_bytes() + added.encode()).replace(b'\n', eol))
                    openbot.uninstall_openbot_bridge([self.workspace], vault=self.vault)
                    self.assertEqual(agents.read_bytes(), expected.encode().replace(b'\n', eol))

    def test_installed_cli_validates_original_spelling_and_vault_for_every_action(self):
        self._install_vault()
        for root in (self.workspace / '..' / self.workspace.name, self.vault / 'notes'):
            for action in ('--install', '--print-config', '--uninstall'):
                with self.subTest(action=action, root=root.name):
                    result = self._beyin('bridge', '--harness', 'openbot', '--project-root', root, action)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse((root / 'AGENTS.md').exists())

    def test_owner_transfer_requires_replace_and_edited_skills_survive(self):
        second = self.root / 'OtherVault'
        second.mkdir()
        roots = [self.workspace]
        openbot.install_openbot_bridge(self.vault, self.state, roots)
        before = snapshot(self.workspace)
        with self.assertRaisesRegex(ValueError, 'another vault'):
            openbot.plan_openbot_bridge(second, roots)
        with self.assertRaisesRegex(ValueError, 'another vault'):
            openbot.install_openbot_bridge(second, self.state, roots)
        with self.assertRaisesRegex(ValueError, 'another vault'):
            openbot.uninstall_openbot_bridge(roots, vault=second)
        self.assertEqual(before, snapshot(self.workspace))
        openbot.install_openbot_bridge(second, self.state, roots, replace=True)
        with self.assertRaisesRegex(ValueError, 'another vault'):
            openbot.uninstall_openbot_bridge(roots, vault=self.vault)
        skill = self.workspace / '.claude/skills/beyin-v3/SKILL.md'
        edited = skill.read_bytes() + b'User customization.\n'
        skill.write_bytes(edited)
        with self.assertRaisesRegex(ValueError, 'preserved'):
            openbot.install_openbot_bridge(second, self.state, roots, replace=True)
        openbot.uninstall_openbot_bridge(roots, vault=second)
        self.assertEqual(skill.read_bytes(), edited)

    def test_bridge_of_an_older_release_is_renewed_with_python3_and_still_removed(self):
        zero = '0' * 64
        old_block, old_skill = openbot._with_old(openbot._block(zero, True))[1], openbot._with_old(openbot._skill(zero))[1]
        self.assertEqual([hashlib.sha256(text).hexdigest() for text in (old_block, old_skill)],  # as 3.41.1 wrote them
                         ['b16bcf9243ef2f75ac2a45cc3d853b4f79f435c9d97aba46f67ac4627c34c4d6',
                          '96af605ac3117e6e7d11dd693f9c4fa09f04cd12e4ea18622d6c16c9fe99efc0'])
        openbot.install_openbot_bridge(self.vault, self.state, [self.workspace])
        agents, *skills = [self.workspace / name for name in
                           ('AGENTS.md', '.agents/skills/beyin-v3/SKILL.md', '.claude/skills/beyin-v3/SKILL.md')]
        owner = openbot.OWNER.search(skills[0].read_bytes())[1]
        for eol in (b'\n', b'\r\n'):
            for step in ('install', 'uninstall'):
                with self.subTest(eol=eol, step=step):
                    user = b'# Ajan' + eol
                    for path in skills:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(old_skill.replace(zero.encode(), owner).replace(b'\n', eol))
                    agents.write_bytes(user + old_block.replace(zero.encode(), owner).replace(b'\n', eol))
                    if step == 'install':
                        openbot.install_openbot_bridge(self.vault, self.state, [self.workspace])
                        for path in (agents, *skills):
                            self.assertNotIn(b'`python beyin.py', path.read_bytes())
                            self.assertIn(b"`python3 beyin.py", path.read_bytes())
                            self.assertEqual(path.read_bytes().count(b'\r'), path.read_bytes().count(b'\n') * (eol != b'\n'))
                    openbot.uninstall_openbot_bridge([self.workspace], vault=self.vault)
                    self.assertEqual(agents.read_bytes(), user)
                    self.assertFalse(any(path.exists() for path in skills))

    def test_later_invalid_target_aborts_all_roots_and_write_failure_rolls_back(self):
        second = self.root / 'Second'
        second.mkdir()
        (second / '.claude').write_bytes(b'ordinary file')
        agents = self.workspace / 'AGENTS.md'
        agents.write_bytes(b'# Fixture  \r\n')
        before = snapshot(self.workspace)
        for operation in (openbot.plan_openbot_bridge,
                          lambda v, r: openbot.install_openbot_bridge(v, self.state, r)):
            with self.assertRaises(ValueError):
                operation(self.vault, [self.workspace, second])
            self.assertEqual(before, snapshot(self.workspace))
        apply = openbot._apply

        def fail_last(path, staged, *recheck):
            if path.name == 'SKILL.md' and '.claude' in path.parts:
                raise OSError('synthetic write failure')
            apply(path, staged, *recheck)

        with patch.object(openbot, '_apply', side_effect=fail_last), self.assertRaises(OSError):
            openbot.install_openbot_bridge(self.vault, self.state, [self.workspace])
        self.assertEqual(before, snapshot(self.workspace))
        self.assertEqual(list(self.workspace.iterdir()), [agents])

    def test_db_inspection_only_opens_memory_and_skips_uncertain_snapshots(self):
        db = self.root / 'openbot.db'
        _create_openbot_db(db, [])
        with patch.object(sqlite3, 'connect', wraps=sqlite3.connect) as connect:
            self.assertEqual(openbot.inspect_workspace(self.workspace)['db_status'], 'skipped')
            self.assertEqual(openbot.inspect_workspace(self.workspace, openbot_db=db)['db_status'], 'ok')
            connect.assert_called_once_with(':memory:')
        for ext in ('-wal', '-shm', '-journal'):
            sidecar = db.with_name(db.name + ext)
            sidecar.touch()
            before = snapshot(self.root)
            with patch.object(sqlite3, 'connect') as connect:
                self.assertEqual(openbot.inspect_workspace(self.workspace, openbot_db=db)['db_status'], 'unavailable')
                connect.assert_not_called()
            self.assertEqual(snapshot(self.root), before)
            sidecar.unlink()
        with closing(sqlite3.connect(db)) as writer:
            self.assertEqual(writer.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
        before = snapshot(self.root)
        self.assertEqual(openbot.inspect_workspace(self.workspace, openbot_db=db)['db_status'], 'unavailable')
        self.assertEqual(snapshot(self.root), before)

    def test_release_package_includes_openbot_module_and_passes_updater_allowlist(self):
        self.assertTrue(updater_allowed('template/.claude/scripts/beyin_v3_openbot.py'))
        pkg = build_package(self.root / 'beyin-v3-3.19.0.zip', '3.19.0', self.env)
        manifest, _ = validate_package(pkg)
        self.assertIn('template/.claude/scripts/beyin_v3_openbot.py', manifest['files'])

        zip_vault = self.root / 'ZipVault'
        zip_vault.mkdir()
        zip_state = self.root / 'zip-state'
        import zipfile
        extracted = self.root / 'pkg-src'
        with zipfile.ZipFile(pkg) as zf:
            zf.extractall(extracted)
        res = run_here(extracted / 'scripts/install_v3.py', ['--vault', zip_vault, '--state', zip_state], self.root, self.env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))

        inst = self._beyin('bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--install', vault=zip_vault)
        self.assertEqual(inst.returncode, 0, inst.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(json.loads(inst.stdout)['status'], 'installed')

        doctor = self._beyin('doctor', vault=zip_vault)
        self.assertEqual(doctor.returncode, 0, doctor.stderr.decode('utf-8', errors='replace'))

    def test_openbot_module_works_after_loader_restores_sys_path(self):
        self._install_vault()
        script = (
            "import importlib.util, sys\n"
            "from pathlib import Path\n"
            "scripts = Path(sys.argv[1])\n"
            "vault = Path(sys.argv[2])\n"
            "state = Path(sys.argv[3])\n"
            "ws = Path(sys.argv[4])\n"
            "orig = sys.path[:]\n"
            "spec = importlib.util.spec_from_file_location('iso_openbot', scripts / 'beyin_v3_openbot.py')\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "sys.modules[spec.name] = mod\n"
            "spec.loader.exec_module(mod)\n"
            "sys.path[:] = orig\n"
            "assert str(scripts) not in sys.path\n"
            "res = mod.install_openbot_bridge(vault, state, [ws])\n"
            "assert res['status'] == 'installed'\n"
            "un = mod.uninstall_openbot_bridge([ws], vault=vault)\n"
            "assert un['status'] == 'uninstalled'\n"
        )
        res = subprocess.run(
            [sys.executable, '-c', script, str(SCRIPTS), str(self.vault), str(self.state), str(self.workspace)],
            cwd=self.root, env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_crlf_converted_bridge_files_plan_reinstall_transfer_and_uninstall_cleanly(self):
        self._install_vault()
        original_crlf = '# Örnek Ajan\r\nKişisel ajan kuralı korunmalı.\r\n'.encode('utf-8')
        agents = self.workspace / 'AGENTS.md'
        agents.write_bytes(original_crlf)

        bridge_files = (
            agents,
            self.workspace / '.agents/skills/beyin-v3/SKILL.md',
            self.workspace / '.claude/skills/beyin-v3/SKILL.md',
        )
        inst = self._beyin('bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--install')
        self.assertEqual(inst.returncode, 0, inst.stderr.decode('utf-8', errors='replace'))

        # Simulate core.autocrlf converting managed bridge files to CRLF.
        for path in bridge_files:
            path.write_bytes(path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
        crlf_snapshots = {path: path.read_bytes() for path in bridge_files}

        printed = self._beyin('bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--print-config')
        self.assertEqual(printed.returncode, 0, printed.stderr.decode('utf-8', errors='replace'))
        plan = json.loads(printed.stdout)
        self.assertEqual(plan['backup_files'], [])
        self.assertEqual({path: state for path, state in plan['files'].items()}, {str(p): 'unchanged' for p in bridge_files})

        reinstalled = self._beyin('bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--install')
        self.assertEqual(reinstalled.returncode, 0, reinstalled.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(json.loads(reinstalled.stdout)['backup_files'], [])
        self.assertEqual({p: p.read_bytes() for p in bridge_files}, crlf_snapshots)

        # Ownership transfer preserves CRLF endings across all managed bridge files.
        second_vault = self.root / 'SecondVault'
        second_vault.mkdir()
        second_state = self.root / 'second-state'
        res2 = install_here(second_vault, second_state, self.env, repeated=False)
        self.assertEqual(res2.returncode, 0, res2.stderr.decode('utf-8', errors='replace'))
        with self.assertRaisesRegex(ValueError, 'another vault'):
            openbot.install_openbot_bridge(second_vault, second_state, [self.workspace])
        transferred = openbot.install_openbot_bridge(second_vault, second_state, [self.workspace], replace=True)
        self.assertEqual(transferred['status'], 'installed')
        for path in bridge_files:
            data = path.read_bytes()
            self.assertIn(b'\r\n', data)
            self.assertNotIn(b'\n', data.replace(b'\r\n', b''))
            self.assertNotEqual(data, crlf_snapshots[path])

        uninstalled = self._beyin('bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--uninstall',
                                  vault=second_vault)
        self.assertEqual(uninstalled.returncode, 0, uninstalled.stderr.decode('utf-8', errors='replace'))
        un_data = json.loads(uninstalled.stdout)
        self.assertEqual(un_data['removed_count'], 3)
        self.assertEqual(agents.read_bytes(), original_crlf)
        self.assertFalse((self.workspace / '.agents/skills/beyin-v3/SKILL.md').exists())
        self.assertFalse((self.workspace / '.claude/skills/beyin-v3/SKILL.md').exists())

        # Case B: created-from-scratch AGENTS.md converted to CRLF is deleted cleanly on uninstall.
        ws_empty = self.root / 'EmptyOpenBot'
        ws_empty.mkdir()
        openbot.install_openbot_bridge(self.vault, self.state, [ws_empty])
        empty_files = (
            ws_empty / 'AGENTS.md',
            ws_empty / '.agents/skills/beyin-v3/SKILL.md',
            ws_empty / '.claude/skills/beyin-v3/SKILL.md',
        )
        for path in empty_files:
            path.write_bytes(path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
        removed = openbot.uninstall_openbot_bridge([ws_empty], vault=self.vault)
        self.assertEqual(removed['removed_count'], 3)
        for path in empty_files:
            self.assertFalse(path.exists())

        # Case C: edited CRLF blocks, mixed LF+CRLF blocks, and edited CRLF skills are never clobbered.
        ws_neg = self.root / 'NegOpenBot'
        ws_neg.mkdir()
        openbot.install_openbot_bridge(self.vault, self.state, [ws_neg])
        neg_agents = ws_neg / 'AGENTS.md'
        neg_crlf = neg_agents.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
        neg_agents.write_bytes(neg_crlf.replace(b'<!-- agents-file:', b'<!-- edited-file:'))
        for action in (
            lambda: openbot.plan_openbot_bridge(self.vault, [ws_neg]),
            lambda: openbot.install_openbot_bridge(self.vault, self.state, [ws_neg]),
            lambda: openbot.uninstall_openbot_bridge([ws_neg], vault=self.vault),
        ):
            with self.assertRaisesRegex(ValueError, 'Unrecognized or edited OpenBot block'):
                action()

        neg_agents.write_bytes(neg_crlf.replace(b'\r\n', b'\n', 1))
        for action in (
            lambda: openbot.plan_openbot_bridge(self.vault, [ws_neg]),
            lambda: openbot.install_openbot_bridge(self.vault, self.state, [ws_neg]),
            lambda: openbot.uninstall_openbot_bridge([ws_neg], vault=self.vault),
        ):
            with self.assertRaisesRegex(ValueError, 'Unrecognized or edited OpenBot block'):
                action()

        neg_agents.write_bytes(neg_crlf)
        for rel in ('.agents/skills/beyin-v3/SKILL.md', '.claude/skills/beyin-v3/SKILL.md'):
            p = ws_neg / rel
            p.write_bytes(p.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
        edited_skill = ws_neg / '.claude/skills/beyin-v3/SKILL.md'
        edited_bytes = edited_skill.read_bytes() + b'User customization.\r\n'
        edited_skill.write_bytes(edited_bytes)
        with self.assertRaisesRegex(ValueError, 'preserved'):
            openbot.install_openbot_bridge(self.vault, self.state, [ws_neg])
        self.assertEqual(edited_skill.read_bytes(), edited_bytes)
        un_neg = openbot.uninstall_openbot_bridge([ws_neg], vault=self.vault)
        self.assertEqual(un_neg['removed_count'], 2)
        self.assertFalse(neg_agents.exists())
        self.assertFalse((ws_neg / '.agents/skills/beyin-v3/SKILL.md').exists())
        self.assertEqual(edited_skill.read_bytes(), edited_bytes)


class OpenBotVaultTildeTest(unittest.TestCase):
    def test_plan_install_and_uninstall_expand_tilde_vault_and_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / "home"
            vault = home / "kasa-\u015eule"
            state = home / "state"
            workspace = home / "proje-1"
            for directory in (vault, state, workspace):
                directory.mkdir(parents=True)
            env = {
                "HOME": str(home),
                "USERPROFILE": str(home),
                "APPDATA": str(home / "appdata"),
            }
            with patch.dict(os.environ, env, clear=False):
                planned = openbot.plan_openbot_bridge("~/kasa-\u015eule", ["~/proje-1"])
                self.assertEqual(planned["project_roots"], [str(workspace.resolve())])

                installed = openbot.install_openbot_bridge(
                    "~/kasa-\u015eule", "~/state", ["~/proje-1"]
                )
                self.assertEqual(installed["status"], "installed")
                self.assertTrue((workspace / "AGENTS.md").is_file())

                removed = openbot.uninstall_openbot_bridge(
                    ["~/proje-1"], vault="~/kasa-\u015eule"
                )
                self.assertEqual(removed["status"], "uninstalled")
                self.assertGreater(removed["removed_count"], 0)

    def test_uninstall_without_a_vault_says_what_is_missing(self):
        with self.assertRaisesRegex(ValueError, "requires a vault"):
            openbot.uninstall_openbot_bridge(["proje-1"], vault=None)


if __name__ == '__main__':
    unittest.main()
