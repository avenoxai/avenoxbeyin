"""Offline OpenBot client, workspace bridge, receipt compatibility, and package contracts."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch
import zipfile

from v3_in_process import beyin_here
from v3_package_helpers import ROOT, ScratchDirectory, build_package, install, isolated_env, run_python, snapshot

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as runtime  # noqa: E402
import beyin_v3_bridge as bridge  # noqa: E402
import beyin_v3_openbot as openbot  # noqa: E402
from beyin_v3_sync import SyncEngine, parse  # noqa: E402
from beyin_v3_update import allowed as updater_allowed, validate_package  # noqa: E402

RELEASED_3_12_RECEIPT_HARNESSES = ('codex', 'claude', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'manual')


def bridge_files(workspace):
    return [workspace / name for name in
            ('AGENTS.md', '.agents/skills/beyin-v3/SKILL.md', '.claude/skills/beyin-v3/SKILL.md')]


def as_crlf(path):
    """What core.autocrlf makes of a managed file."""
    path.write_bytes(path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))


class OpenBotCase(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-openbot-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'Beyin Ölçüm Vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        self.workspace = self.root / 'OpenBot' / 'Agents' / 'ornek-ajan'
        self.workspace.mkdir(parents=True)

    def openbot_db(self, *agents):
        """The projection_agents schema shipped by OpenBot 0.81.x."""
        path = self.root / 'openbot.db'
        with closing(sqlite3.connect(path)) as db:
            db.execute(
                'CREATE TABLE projection_agents (agent_id TEXT PRIMARY KEY, thread_id TEXT, model TEXT NOT NULL, '
                'updated_at TEXT, sort_order INTEGER NOT NULL, '
                'agent_json TEXT NOT NULL CHECK(json_valid(agent_json)), last_event_sequence INTEGER NOT NULL)')
            db.executemany('INSERT INTO projection_agents VALUES (?, ?, ?, ?, 0, ?, 1)', [
                (row['id'], 'thread-' + row['id'], 'test-model', '2026-11-28T12:00:00Z', json.dumps(row))
                for row in agents])
            db.commit()
        return path

    def in_another_vault(self):
        return self.assertRaisesRegex(ValueError, 'another vault')


class InstalledOpenBotTest(OpenBotCase):
    """The installed beyin.py, run in the test process except where a test starts it itself."""

    def setUp(self):
        super().setUp()
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'notes/karar.md').write_text('# Karar\n\nAçık kaynak OpenBot entegrasyonu.\n', encoding='utf-8')

    def beyin(self, *args):
        done = beyin_here(self.vault, self.env, *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode('utf-8')

    def bridge(self, *args, workspace=None):
        return self.beyin('bridge', '--harness', 'openbot', '--project-root', workspace or self.workspace, *args)

    def test_openbot_is_registered_and_cli_enforces_privacy(self):
        self.assertIn('openbot', runtime.HARNESSES)
        self.assertIn('openbot', runtime.RECEIPT_CLIENTS)
        (self.vault / 'notes/gizli.md').write_text(
            '---\nvisibility: private\n---\n# Gizli\nOPENBOT_PRIVATE_CANARY kaynak.\n', encoding='utf-8')
        found = self.beyin('context', 'kaynak', '--harness', 'openbot')
        self.assertNotIn('OPENBOT_PRIVATE_CANARY', found)
        self.assertNotIn('notes/gizli.md', found)
        data = json.loads(self.beyin('context', 'OpenBot', '--harness', 'openbot'))
        self.assertEqual([r['source'] for r in data['records']], ['notes/karar.md'])

    def test_openbot_receipt_writes_backward_compatible_frontmatter(self):
        for _ in range(2):
            self.beyin('receipt', '--harness', 'openbot', '--event-id', 'ob-evt-1',
                       '--summary', 'OpenBot işi tamamlandı.', '--ref', 'notes/karar.md')
        source, = (self.vault / 'receipts').glob('*.md')
        metadata, _ = parse(source.read_text(encoding='utf-8'))
        self.assertEqual((metadata['harness'], metadata['client']), ('manual', 'openbot'))
        self.assertIn(metadata['harness'], RELEASED_3_12_RECEIPT_HARNESSES)

        def indexed_harness(state):
            with closing(sqlite3.connect(state / 'memory.sqlite3')) as db:
                payload, = db.execute('SELECT payload FROM receipts WHERE id=?', ('ob-evt-1',)).fetchone()
            return json.loads(payload)['harness']

        before = source.read_bytes()
        self.assertEqual(json.loads(self.beyin('sync'))['status'], 'succeeded')
        self.assertEqual(indexed_harness(self.state), 'openbot')
        old_state = self.root / 'old-state'
        with patch('beyin_v3_sync.RECEIPT_CLIENTS', ('pi', 'dsh')):
            self.assertEqual(SyncEngine(self.vault, old_state).sync()['status'], 'succeeded')
        self.assertEqual(indexed_harness(old_state), 'manual')
        self.assertEqual(source.read_bytes(), before)

    def test_openbot_bridge_print_config_install_idempotency_and_uninstall(self):
        agents, *skills = files = bridge_files(self.workspace)
        agents.write_text('# Örnek Ajan\nKişisel ajan kuralı korunmalı.\n', encoding='utf-8')
        user_skill = self.workspace / '.agents/skills/user-custom/SKILL.md'
        user_skill.parent.mkdir(parents=True)
        user_skill.write_text('---\nname: user-custom\ndescription: keep me\n---\nUser skill\n', encoding='utf-8')
        backup, second_backup = self.workspace / 'AGENTS.md.bak', self.workspace / 'AGENTS.md.bak.1'

        before = snapshot(self.workspace)
        printed = self.bridge('--print-config')
        self.assertNotIn('Kişisel ajan kuralı', printed)
        plan = json.loads(printed)
        self.assertEqual(plan['harness'], 'openbot')
        self.assertEqual(plan['backup_files'], [str(backup)])
        self.assertTrue(any('full copy' in warning for warning in plan['warnings']))
        self.assertLessEqual({str(path) for path in files}, set(plan['files']))
        self.assertEqual(snapshot(self.workspace), before)

        human = self.bridge('--install', '--human')
        self.assertIn('OpenBot çalışma alanı köprüsü kuruldu', human)
        self.assertIn(str(backup), human)
        self.assertTrue(backup.is_file())
        installed = agents.read_text(encoding='utf-8')
        for part in (openbot.OPENBOT_START, 'Kişisel ajan kuralı korunmalı.', '--harness openbot'):
            self.assertIn(part, installed)
        for skill in skills:
            self.assertTrue(skill.is_file())

        # Installing an unchanged workspace again makes no second backup.
        for action in ('--print-config', '--install'):
            self.assertEqual(json.loads(self.bridge(action))['backup_files'], [])
        self.assertFalse(second_backup.exists())

        refused = beyin_here(self.vault, self.env, 'bridge', '--harness', 'openbot', '--uninstall')
        self.assertNotEqual(refused.returncode, 0, 'uninstall needs a --project-root')
        removed = json.loads(self.bridge('--uninstall'))
        self.assertEqual((removed['status'], removed['removed_count']), ('uninstalled', 3))
        self.assertEqual(removed['backup_files'], [str(second_backup)])
        self.assertEqual(second_backup.read_text(encoding='utf-8'), installed)
        after = agents.read_text(encoding='utf-8')
        self.assertNotIn(openbot.OPENBOT_START, after)
        self.assertIn('Kişisel ajan kuralı korunmalı.', after)
        for skill in skills:
            self.assertFalse(skill.exists())
        self.assertTrue(user_skill.is_file())

    def test_readonly_openbot_db_inspection_diagnostics_and_no_pii_leak(self):
        restricted, full = self.root / 'OpenBot/Agents/claude-restricted', self.root / 'OpenBot/Agents/opencode-full'
        restricted.mkdir()
        full.mkdir()
        db_path = self.openbot_db(
            {'id': 'agent-claude', 'name': 'SECRET_AGENT_NAME', 'description': 'SECRET_DESCRIPTION_CANARY',
             'preview': 'SECRET_PREVIEW_CANARY', 'provider': 'claude', 'access': 'workspace', 'memory': True,
             'additionalFolders': [], 'workspacePath': str(restricted)},
            {'id': 'agent-opencode', 'name': 'OpencodeAgent', 'description': 'ANOTHER_SECRET_CANARY',
             'provider': 'opencode', 'access': 'full', 'memory': False, 'additionalFolders': [str(self.vault)],
             'workspacePath': str(full)})
        before = db_path.read_bytes()
        printed = self.bridge('--project-root', full, '--openbot-db', db_path, '--install', workspace=restricted)
        self.assertEqual(db_path.read_bytes(), before, 'openbot.db must remain untouched')
        for secret in ('SECRET_AGENT_NAME', 'SECRET_DESCRIPTION_CANARY', 'SECRET_PREVIEW_CANARY',
                       'ANOTHER_SECRET_CANARY'):
            self.assertNotIn(secret, printed)
        payload = json.loads(printed)
        warnings = '\n'.join(payload['warnings'])
        for part in ('allowManagedHooksOnly', 'Use my Claude Code setup', 'built-in agent memory',
                     'Additional folders'):
            self.assertIn(part, warnings)
        commands = '\n'.join(payload['recommended_commands'])
        self.assertIn('bridge --harness claude', commands)
        self.assertIn('bridge --harness opencode', commands)

    def test_installed_cli_validates_original_spelling_and_vault_for_every_action(self):
        for root in (self.workspace / '..' / self.workspace.name, self.vault / 'notes'):
            for action in ('--install', '--print-config', '--uninstall'):
                with self.subTest(action=action, root=root.name):
                    result = beyin_here(self.vault, self.env, 'bridge', '--harness', 'openbot',
                                        '--project-root', root, action)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse((root / 'AGENTS.md').exists())

    def test_crlf_converted_bridge_files_plan_reinstall_transfer_and_uninstall_cleanly(self):
        original = '# Örnek Ajan\r\nKişisel ajan kuralı korunmalı.\r\n'.encode('utf-8')
        agents, *skills = files = bridge_files(self.workspace)
        agents.write_bytes(original)
        self.bridge('--install')
        for path in files:
            as_crlf(path)
        converted = {path: path.read_bytes() for path in files}

        plan = json.loads(self.bridge('--print-config'))
        self.assertEqual(plan['backup_files'], [])
        self.assertEqual(plan['files'], {str(path): 'unchanged' for path in files})
        self.assertEqual(json.loads(self.bridge('--install'))['backup_files'], [])
        self.assertEqual({path: path.read_bytes() for path in files}, converted)

        # Ownership transfer keeps the CRLF line ends of all three files.
        second = self.root / 'SecondVault'
        second.mkdir()
        with self.in_another_vault():
            openbot.install_openbot_bridge(second, self.state, [self.workspace])
        transferred = openbot.install_openbot_bridge(second, self.state, [self.workspace], replace=True)
        self.assertEqual(transferred['status'], 'installed')
        for path in files:
            data = path.read_bytes()
            self.assertIn(b'\r\n', data)
            self.assertNotIn(b'\n', data.replace(b'\r\n', b''))
            self.assertNotEqual(data, converted[path])
        removed = openbot.uninstall_openbot_bridge([self.workspace], vault=second)
        self.assertEqual(removed['removed_count'], 3)
        self.assertEqual(agents.read_bytes(), original)
        for skill in skills:
            self.assertFalse(skill.exists())


class OpenBotBridgeTest(OpenBotCase):
    """The bridge functions over a vault folder that needs no installation."""

    def setUp(self):
        super().setUp()
        self.agents = self.workspace / 'AGENTS.md'

    def plan(self, *workspaces, vault=None):
        return openbot.plan_openbot_bridge(vault or self.vault, workspaces or [self.workspace])

    def install(self, *workspaces, vault=None, **options):
        return openbot.install_openbot_bridge(vault or self.vault, self.state, workspaces or [self.workspace],
                                              **options)

    def uninstall(self, *workspaces, vault=None):
        return openbot.uninstall_openbot_bridge(workspaces or [self.workspace], vault=vault or self.vault)

    def test_openbot_preserves_unowned_skills_refuses_vault_and_symlinks(self):
        with self.assertRaises(ValueError):
            bridge.install_bridge(self.vault, self.state, 'openbot', [self.vault])

        # A beyin-v3 skill that is not ours blocks the install with zero writes.
        unowned = self.workspace / '.agents/skills/beyin-v3/SKILL.md'
        unowned.parent.mkdir(parents=True)
        unowned.write_text('# User-owned custom skill\n', encoding='utf-8')
        before = snapshot(self.workspace)
        with self.assertRaises(ValueError):
            bridge.install_bridge(self.vault, self.state, 'openbot', [self.workspace])
        self.assertEqual(snapshot(self.workspace), before)

        unowned.unlink()
        target = self.root / 'outside.md'
        target.write_text('outside', encoding='utf-8')
        try:
            self.agents.symlink_to(target)
        except OSError:
            self.skipTest('Symlinks unsupported in this environment')
        with self.assertRaises(ValueError):
            bridge.install_bridge(self.vault, self.state, 'openbot', [self.workspace])
        self.assertEqual(target.read_text(encoding='utf-8'), 'outside')

    def test_managed_frame_round_trips_user_bytes_and_plan_is_private(self):
        for original in (b'', b'  \r\n', b'\xef\xbb\xbf# Header\r\nfixture-line  \r\n\r\n', b'fixture-line \xff'):
            with self.subTest(original=original):
                self.agents.write_bytes(original)
                plan = self.plan()
                self.assertNotIn('fixture-line', json.dumps(plan))
                self.install()
                installed = self.agents.read_bytes()
                self.assertTrue(installed.startswith(original))
                for path in plan['files']:
                    self.assertNotIn(os.fsencode(self.vault), Path(path).read_bytes())
                    self.assertNotIn(os.fsencode(self.workspace), Path(path).read_bytes())
                suffix = b'\r\nextra line  \r\n' if original else b''
                self.agents.write_bytes(installed + suffix)
                self.uninstall()
                self.assertEqual(self.agents.read_bytes(), original + suffix)

    def test_openbot_uninstall_deletes_agents_md_only_when_no_user_text_remains(self):
        for name, change in (('as installed', lambda path: None), ('converted to CRLF', as_crlf)):
            with self.subTest(name):
                self.install()
                for path in bridge_files(self.workspace):
                    self.assertTrue(path.is_file())
                    change(path)
                self.assertEqual(self.uninstall()['removed_count'], 3)
                for path in bridge_files(self.workspace):
                    self.assertFalse(path.exists())

    def test_edited_or_mixed_blocks_and_edited_crlf_skills_are_never_clobbered(self):
        self.install()
        for path in bridge_files(self.workspace):
            as_crlf(path)
        converted = self.agents.read_bytes()
        for name, text in (('edited', converted.replace(b'<!-- agents-file:', b'<!-- edited-file:')),
                           ('mixed line ends', converted.replace(b'\r\n', b'\n', 1))):
            self.agents.write_bytes(text)
            for action in (self.plan, self.install, self.uninstall):
                with self.subTest(name, action=action.__name__), \
                        self.assertRaisesRegex(ValueError, 'Unrecognized or edited OpenBot block'):
                    action()
            self.assertEqual(self.agents.read_bytes(), text)
        self.agents.write_bytes(converted)
        _, untouched, skill = bridge_files(self.workspace)
        edited = skill.read_bytes() + b'User customization.\r\n'
        skill.write_bytes(edited)
        with self.assertRaisesRegex(ValueError, 'preserved'):
            self.install()
        self.assertEqual(skill.read_bytes(), edited)
        self.assertEqual(self.uninstall()['removed_count'], 2)
        self.assertFalse(self.agents.exists())
        self.assertFalse(untouched.exists())
        self.assertEqual(skill.read_bytes(), edited)

    def test_owner_transfer_requires_replace_and_edited_skills_survive(self):
        second = self.root / 'OtherVault'
        second.mkdir()
        self.install()
        before = snapshot(self.workspace)
        for action in (self.plan, self.install, self.uninstall):
            with self.subTest(action=action.__name__), self.in_another_vault():
                action(vault=second)
        self.assertEqual(before, snapshot(self.workspace))
        self.install(vault=second, replace=True)
        with self.in_another_vault():
            self.uninstall()
        skill = self.workspace / '.claude/skills/beyin-v3/SKILL.md'
        edited = skill.read_bytes() + b'User customization.\n'
        skill.write_bytes(edited)
        with self.assertRaisesRegex(ValueError, 'preserved'):
            self.install(vault=second, replace=True)
        self.uninstall(vault=second)
        self.assertEqual(skill.read_bytes(), edited)

    def test_later_invalid_target_aborts_all_roots_and_write_failure_rolls_back(self):
        second = self.root / 'Second'
        second.mkdir()
        (second / '.claude').write_bytes(b'ordinary file')
        self.agents.write_bytes(b'# Fixture  \r\n')
        before = snapshot(self.workspace)
        for action in (self.plan, self.install):
            with self.assertRaises(ValueError):
                action(self.workspace, second)
            self.assertEqual(before, snapshot(self.workspace))
        apply = openbot._apply

        def fail_last(path, staged, *recheck):
            if path.name == 'SKILL.md' and '.claude' in path.parts:
                raise OSError('synthetic write failure')
            apply(path, staged, *recheck)

        with patch.object(openbot, '_apply', side_effect=fail_last), self.assertRaises(OSError):
            self.install()
        self.assertEqual(before, snapshot(self.workspace))
        self.assertEqual(list(self.workspace.iterdir()), [self.agents])

    def test_db_inspection_only_opens_memory_and_skips_uncertain_snapshots(self):
        db = self.openbot_db()

        def status(path):
            return openbot.inspect_workspace(self.workspace, vault=self.vault, openbot_db=path)['db_status']

        with patch.object(sqlite3, 'connect', wraps=sqlite3.connect) as connect:
            self.assertEqual(openbot.inspect_workspace(self.workspace)['db_status'], 'skipped')
            self.assertEqual(status(db), 'ok')
            connect.assert_called_once_with(':memory:')
        broken = self.root / 'bad-openbot.db'
        broken.write_text('not a sqlite db', encoding='utf-8')
        self.assertEqual(status(broken), 'unavailable')
        for ext in ('-wal', '-shm', '-journal'):
            sidecar = db.with_name(db.name + ext)
            sidecar.touch()
            before = snapshot(self.root)
            with patch.object(sqlite3, 'connect') as connect:
                self.assertEqual(status(db), 'unavailable')
                connect.assert_not_called()
            self.assertEqual(snapshot(self.root), before)
            sidecar.unlink()
        with closing(sqlite3.connect(db)) as writer:
            self.assertEqual(writer.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
        before = snapshot(self.root)
        self.assertEqual(status(db), 'unavailable')
        self.assertEqual(snapshot(self.root), before)

    def test_release_package_installs_and_runs_the_openbot_bridge(self):
        # The way of a user without this checkout, in real processes.
        self.assertTrue(updater_allowed('template/.claude/scripts/beyin_v3_openbot.py'))
        package = build_package(self.root / 'beyin-v3-3.19.0.zip', '3.19.0', self.env)
        manifest, _ = validate_package(package)
        self.assertIn('template/.claude/scripts/beyin_v3_openbot.py', manifest['files'])
        extracted = self.root / 'pkg-src'
        with zipfile.ZipFile(package) as archive:
            archive.extractall(extracted)

        def run(script, *args):
            done = run_python(script, args, self.vault, self.env)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
            return json.loads(done.stdout)

        run(extracted / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.state)
        installed = run(self.vault / 'beyin.py', 'bridge', '--harness', 'openbot', '--project-root', self.workspace,
                        '--install')
        self.assertEqual(installed['status'], 'installed')
        run(self.vault / 'beyin.py', 'doctor')

    def test_openbot_module_works_after_loader_restores_sys_path(self):
        script = self.root / 'loader.py'
        script.write_text('''import importlib.util, sys
from pathlib import Path
scripts, vault, state, workspace = map(Path, sys.argv[1:])
path = sys.path[:]
spec = importlib.util.spec_from_file_location('iso_openbot', scripts / 'beyin_v3_openbot.py')
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
sys.path[:] = path
assert str(scripts) not in sys.path
print(module.install_openbot_bridge(vault, state, [workspace])['status'])
print(module.uninstall_openbot_bridge([workspace], vault=vault)['status'])
''', encoding='utf-8')
        done = run_python(script, [SCRIPTS, self.vault, self.state, self.workspace], self.root, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.split(), [b'installed', b'uninstalled'])


if __name__ == '__main__':
    unittest.main()
