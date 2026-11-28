"""Offline OpenBot client, workspace bridge, receipt compatibility, and package contracts."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import build_package, clean_environ, inherited_env, install, isolated_env, run_python, snapshot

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
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-openbot-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'Beyin Ölçüm Vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.home = self.root / 'home'
        self.env = isolated_env(self.home)
        self.workspace = self.root / 'OpenBot' / 'Agents' / 'ornek-ajan'
        self.workspace.mkdir(parents=True)

    def _install_vault(self):
        res = install(self.vault, self.state, self.env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'notes/karar.md').write_text('# Karar\n\nAçık kaynak OpenBot entegrasyonu.\n', encoding='utf-8')
        return self.vault / 'beyin.py'

    def test_openbot_is_registered_and_cli_enforces_privacy(self):
        self.assertIn('openbot', runtime.HARNESSES)
        self.assertIn('openbot', runtime.RECEIPT_CLIENTS)
        entry = self._install_vault()
        (self.vault / 'notes/gizli.md').write_text(
            '---\nvisibility: private\n---\n# Gizli\nOPENBOT_PRIVATE_CANARY kaynak.\n', encoding='utf-8')
        res = run_python(entry, ['context', 'kaynak', '--harness', 'openbot'], self.vault, self.env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        self.assertNotIn(b'OPENBOT_PRIVATE_CANARY', res.stdout)
        self.assertNotIn(b'notes/gizli.md', res.stdout)

        ok = run_python(entry, ['context', 'OpenBot', '--harness', 'openbot'], self.vault, self.env)
        self.assertEqual(ok.returncode, 0, ok.stderr.decode('utf-8', errors='replace'))
        data = json.loads(ok.stdout)
        self.assertEqual([r['source'] for r in data['records']], ['notes/karar.md'])

    def test_openbot_receipt_writes_backward_compatible_frontmatter(self):
        entry = self._install_vault()
        args = ('receipt', '--harness', 'openbot', '--event-id', 'ob-evt-1',
                '--summary', 'OpenBot işi tamamlandı.', '--ref', 'notes/karar.md')
        for _ in range(2):
            res = run_python(entry, args, self.vault, self.env)
            self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        sources = list((self.vault / 'receipts').glob('*.md'))
        self.assertEqual(len(sources), 1)
        metadata, _ = parse(sources[0].read_text(encoding='utf-8'))
        self.assertEqual(metadata['harness'], 'manual')
        self.assertEqual(metadata['client'], 'openbot')
        self.assertIn(metadata['harness'], RELEASED_3_12_RECEIPT_HARNESSES)

        before = sources[0].read_bytes()
        sync = run_python(entry, ['sync'], self.vault, self.env)
        self.assertEqual(sync.returncode, 0, sync.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(json.loads(sync.stdout)['status'], 'succeeded')
        self.assertEqual(sources[0].read_bytes(), before)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT payload FROM receipts WHERE id=?', ('ob-evt-1',)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(json.loads(row[0])['harness'], 'openbot')

        # Older engine rollback sanity: SyncEngine validates manual+client as manual if removed from RECEIPT_CLIENTS.
        orig_clients = runtime.RECEIPT_CLIENTS
        try:
            import beyin_v3_sync as sync_mod
            sync_mod.RECEIPT_CLIENTS = ('pi', 'dsh')
            old_state = self.root / 'old-state'
            old_engine = SyncEngine(self.vault, old_state)
            report = old_engine.sync()
            self.assertEqual(report['status'], 'succeeded')
        finally:
            import beyin_v3_sync as sync_mod
            sync_mod.RECEIPT_CLIENTS = orig_clients

    def test_openbot_bridge_print_config_install_idempotency_and_uninstall(self):
        entry = self._install_vault()
        agents_md = self.workspace / 'AGENTS.md'
        agents_md.write_text('# Örnek Ajan\nKişisel ajan kuralı korunmalı.\n', encoding='utf-8')
        user_skill = self.workspace / '.agents/skills/user-custom/SKILL.md'
        user_skill.parent.mkdir(parents=True)
        user_skill.write_text('---\nname: user-custom\ndescription: keep me\n---\nUser skill\n', encoding='utf-8')

        before_print = snapshot(self.workspace)
        printed = run_python(entry, ['bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--print-config'],
                             self.vault, self.env)
        self.assertEqual(printed.returncode, 0, printed.stderr.decode('utf-8', errors='replace'))
        plan = json.loads(printed.stdout)
        self.assertEqual(plan['harness'], 'openbot')
        self.assertIn(str(agents_md), plan['files'])
        self.assertIn(str(self.workspace / '.agents/skills/beyin-v3/SKILL.md'), plan['files'])
        self.assertIn(str(self.workspace / '.claude/skills/beyin-v3/SKILL.md'), plan['files'])
        self.assertEqual(snapshot(self.workspace), before_print)

        installed = run_python(entry, ['bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--install', '--human'],
                               self.vault, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        human_out = installed.stdout.decode('utf-8')
        self.assertIn('OpenBot çalışma alanı köprüsü kuruldu', human_out)
        self.assertTrue((self.workspace / 'AGENTS.md.bak').is_file())
        md_text = agents_md.read_text(encoding='utf-8')
        self.assertIn(openbot.OPENBOT_START, md_text)
        self.assertIn('Kişisel ajan kuralı korunmalı.', md_text)
        self.assertIn('--harness openbot', md_text)
        self.assertTrue((self.workspace / '.agents/skills/beyin-v3/SKILL.md').is_file())
        self.assertTrue((self.workspace / '.claude/skills/beyin-v3/SKILL.md').is_file())

        # Re-installing unchanged workspace is idempotent (no second backup).
        reinstalled = run_python(entry, ['bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--install'],
                                 self.vault, self.env)
        self.assertEqual(reinstalled.returncode, 0, reinstalled.stderr.decode('utf-8', errors='replace'))
        self.assertFalse((self.workspace / 'AGENTS.md.bak.1').exists())

        # Uninstall without --project-root must fail clearly.
        bad_un = run_python(entry, ['bridge', '--harness', 'openbot', '--uninstall'], self.vault, self.env)
        self.assertNotEqual(bad_un.returncode, 0)

        uninstalled = run_python(entry, ['bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--uninstall'],
                                 self.vault, self.env)
        self.assertEqual(uninstalled.returncode, 0, uninstalled.stderr.decode('utf-8', errors='replace'))
        un_data = json.loads(uninstalled.stdout)
        self.assertEqual(un_data['status'], 'uninstalled')
        self.assertEqual(un_data['removed_count'], 3)
        md_after = agents_md.read_text(encoding='utf-8')
        self.assertNotIn(openbot.OPENBOT_START, md_after)
        self.assertIn('Kişisel ajan kuralı korunmalı.', md_after)
        self.assertFalse((self.workspace / '.agents/skills/beyin-v3').exists())
        self.assertFalse((self.workspace / '.claude/skills/beyin-v3').exists())
        self.assertTrue(user_skill.is_file())

    def test_openbot_uninstall_deletes_empty_agents_md_only_when_no_user_text_remains(self):
        self._install_vault()
        openbot.install_openbot_bridge(self.vault, self.state, [self.workspace])
        self.assertTrue((self.workspace / 'AGENTS.md').is_file())
        openbot.uninstall_openbot_bridge([self.workspace])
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
        entry = self._install_vault()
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

        res = run_python(
            entry,
            ['bridge', '--harness', 'openbot', '--project-root', str(ws_claude), '--project-root', str(ws_opencode),
             '--openbot-db', str(db_path), '--install'],
            self.vault, self.env,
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
        self.assertIn('bridge --harness claude', cmds_text)
        self.assertIn('bridge --harness opencode', cmds_text)

        # Corrupt or symlink openbot.db degrades safely without blocking install.
        bad_db = self.root / 'bad-openbot.db'
        bad_db.write_text('not a sqlite db', encoding='utf-8')
        inspected = openbot.inspect_workspace(ws_claude, vault=self.vault, openbot_db=bad_db)
        self.assertEqual(inspected['db_status'], 'unavailable')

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
        res = run_python(extracted / 'scripts/install_v3.py', ['--vault', zip_vault, '--state', zip_state], self.root, self.env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))

        inst = run_python(zip_vault / 'beyin.py', ['bridge', '--harness', 'openbot', '--project-root', str(self.workspace), '--install'],
                          zip_vault, self.env)
        self.assertEqual(inst.returncode, 0, inst.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(json.loads(inst.stdout)['status'], 'installed')

        doctor = run_python(zip_vault / 'beyin.py', ['doctor'], zip_vault, self.env)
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
            "un = mod.uninstall_openbot_bridge([ws])\n"
            "assert un['status'] == 'uninstalled'\n"
        )
        res = subprocess.run(
            [sys.executable, '-c', script, str(SCRIPTS), str(self.vault), str(self.state), str(self.workspace)],
            cwd=self.root, env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == '__main__':
    unittest.main()
