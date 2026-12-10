"""The in-process CLI runner shared by long-lived Beyin processes (beyin_v3_embedded).

It reproduces the web view's private runner (beyin_v3_web.Core) and adds the permanent scrub
a chat server needs. These tests pin the behaviour both rely on: the session variables are out
of view during a command and gone for good after a scrub, failures keep the engine's message
out of the return path a caller might forward, the runtime notices an update, and the index is
opened read-only.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beyin_v3_embedded as embedded  # noqa: E402
import beyin_v3_web as web  # noqa: E402
from v3_package_helpers import clean_environ, snapshot  # noqa: E402

CLI = embedded.load_cli()


class Fixture(unittest.TestCase):
    def setUp(self):
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault = self.root / 'Kasa İ 🧠'
        self.state = self.root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/acik.md').write_text('Açık EMBEDDED7731 not.\n', encoding='utf-8')
        (self.vault / '.beyin-version').write_text('3.1.0\n', encoding='utf-8')
        self.runtime = embedded.Runtime(self.vault, self.state, CLI)


class RunnerTest(Fixture):
    def test_session_variables_are_out_of_view_during_a_command_and_back_after(self):
        values = {name: 'oturum-' + str(index) for index, name in enumerate(embedded.SESSION_VARIABLES)}
        os.environ.update(values)
        seen = {}

        def main(arguments, return_result=False, outside_check=True):
            seen['environment'] = {name: os.environ.get(name) for name in embedded.SESSION_VARIABLES}
            seen['arguments'], seen['outside_check'] = arguments, outside_check
            return {'status': 'ok'}, 0

        with patch.object(self.runtime.cli, 'main', main):
            self.assertEqual(self.runtime.run('sync'), {'status': 'ok'})
        self.assertEqual(set(seen['environment'].values()), {None})
        self.assertEqual(seen['arguments'], ['--vault', str(self.vault), '--state', str(self.state), 'sync'])
        self.assertIs(seen['outside_check'], True)
        self.assertEqual({name: os.environ[name] for name in values}, values)

    def test_the_web_views_variables_are_all_covered(self):
        self.assertLessEqual(set(web.SESSION_VARIABLES), set(embedded.SESSION_VARIABLES))
        self.assertIn('BEYIN_V3_SESSION_ID', embedded.SESSION_VARIABLES)

    def test_scrub_removes_for_good_and_returns_names_only(self):
        os.environ.update(CLAUDE_CODE_SESSION_ID='gizli-oturum', BEYIN_V3_SESSION_ID='ikinci')
        removed = embedded.scrub_session_environment()
        self.assertEqual(removed, ['CLAUDE_CODE_SESSION_ID', 'BEYIN_V3_SESSION_ID'])
        self.assertNotIn('CLAUDE_CODE_SESSION_ID', os.environ)
        self.assertNotIn('gizli-oturum', json.dumps(removed))
        self.assertEqual(embedded.scrub_session_environment(), [])
        other = {'PI_SESSION_ID': 'x', 'PATH': 'y'}
        self.assertEqual(embedded.scrub_session_environment(other), ['PI_SESSION_ID'])
        self.assertEqual(other, {'PATH': 'y'})

    def test_a_real_command_and_a_failing_one(self):
        result = self.runtime.run('sync')
        self.assertEqual(result['status'], 'succeeded')
        with self.assertRaises(embedded.CommandFailed) as caught:
            self.runtime.run('note-read', '../dışarı.md')
        self.assertTrue(caught.exception.name)
        self.assertNotEqual(caught.exception.code, 0)
        # The engine's own message is kept on the exception, never in str(): a caller that shows
        # errors to a remote model forwards nothing of it by accident.
        self.assertEqual(str(caught.exception), caught.exception.name)

    def test_json_requests_stay_in_a_private_state_folder_and_are_removed(self):
        self.runtime.run('sync')
        seen = {}
        real = self.runtime.cli.main

        def main(arguments, return_result=False, outside_check=True):
            path = Path(arguments[arguments.index('--file') + 1])
            seen['folder'], seen['payload'] = path.parent, json.loads(path.read_text(encoding='utf-8'))
            return real(arguments, return_result=return_result, outside_check=outside_check)

        with patch.object(self.runtime.cli, 'main', main):
            self.runtime.run_json('task-create', {
                'source': 'tasks/deneme.md', 'text': 'Görev gövdesi.',
                'metadata': {'id': 'deneme', 'title': 'Deneme görevi', 'status': 'active', 'owner': 'ben'}},
                owner='sohbet')
        self.assertEqual(seen['folder'], self.state / 'sohbet')
        self.assertEqual(seen['payload']['metadata']['title'], 'Deneme görevi')
        self.assertEqual(list((self.state / 'sohbet').iterdir()), [])
        if os.name != 'nt':
            self.assertEqual((self.state / 'sohbet').stat().st_mode & 0o077, 0)

    def test_the_index_opens_read_only_and_a_missing_one_is_a_value_error(self):
        with self.assertRaises(ValueError):
            self.runtime.store()
        self.runtime.run('sync')
        before = (snapshot(self.vault), snapshot(self.state))
        store = self.runtime.store(busy_timeout=1)
        self.assertTrue(store.read_only)
        ident = next(record['id'] for record in store._records() if record['source'] == 'notes/acik.md')
        self.assertIn('EMBEDDED7731', embedded.Runtime.row(store, ident)['text'])
        self.assertIsNone(embedded.Runtime.row(store, 'yok'))
        self.assertIsNone(embedded.Runtime.row(store, None))
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)


class RuntimeChangeTest(Fixture):
    def test_a_new_version_stamp_or_a_pending_update_is_noticed(self):
        self.assertEqual(self.runtime.started_version, '3.1.0')
        self.assertFalse(self.runtime.runtime_changed())
        (self.state / 'update-journal.json').parent.mkdir(parents=True, exist_ok=True)
        (self.state / 'update-journal.json').write_text('{}', encoding='utf-8')
        self.assertTrue(self.runtime.update_pending())
        self.assertFalse(self.runtime.version_changed())
        self.assertTrue(self.runtime.runtime_changed())
        (self.state / 'update-journal.json').unlink()
        (self.vault / '.beyin-version').write_text('3.2.0\n', encoding='utf-8')
        self.assertTrue(self.runtime.version_changed())
        self.assertTrue(self.runtime.runtime_changed())
        (self.vault / '.beyin-version').unlink()
        self.assertTrue(self.runtime.version_changed())


class VersionStampTest(Fixture):
    def test_only_a_release_version_in_a_small_regular_file_is_read(self):
        stamp = self.vault / '.beyin-version'
        for content, expected in (('3.1.0\n', '3.1.0'), ('  3.24.10  \n', '3.24.10'), ('3.1\n', None),
                                  ('3.1.0-dev\n', None), ('3.1.0\n<script>', None), ('x' * 100, None),
                                  ('', None), ('\ufeff3.1.0', None), ('03.1.0', None)):
            stamp.write_text(content, encoding='utf-8')
            with self.subTest(content=content):
                self.assertEqual(self.runtime.version(), expected)
        stamp.unlink()
        self.assertIsNone(self.runtime.version())
        if os.name != 'nt':
            (self.root / 'baska').write_text('9.9.9\n', encoding='utf-8')
            os.symlink(self.root / 'baska', stamp)
            self.assertIsNone(self.runtime.version())


class IndexRefreshTest(Fixture):
    def test_the_index_refresh_reads_markdown_and_writes_no_vault_file(self):
        self.runtime.run('sync')
        (self.vault / 'notes/yeni.md').write_text('Yeni TAZE7731 not.\n', encoding='utf-8')
        os.environ['CLAUDE_CODE_SESSION_ID'] = 'oturum'
        seen = {}
        real = self.runtime.cli.load_sync

        def load_sync():
            engine = real()

            class Watching(engine):
                def sync(self, *arguments, **options):
                    seen['options'] = options
                    seen['session'] = os.environ.get('CLAUDE_CODE_SESSION_ID')
                    return super().sync(*arguments, **options)
            return Watching

        before = snapshot(self.vault)
        with patch.object(self.runtime.cli, 'load_sync', load_sync):
            result = self.runtime.refresh_index()
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(seen, {'options': {'index_only': True}, 'session': None})
        self.assertEqual(os.environ['CLAUDE_CODE_SESSION_ID'], 'oturum')
        self.assertEqual(snapshot(self.vault), before)
        store = self.runtime.store()
        self.assertTrue(any(record['source'] == 'notes/yeni.md' for record in store._records()))


class PackagingTest(unittest.TestCase):
    def test_the_chat_modules_pass_the_updaters_own_allowlist(self):
        import beyin_v3_update as updater
        for name in ('beyin_v3_embedded.py', 'beyin_v3_sohbet.py', 'beyin_v3_mcp_wire.py', 'beyin_v3_sohbet_kur.py'):
            self.assertTrue(updater.allowed('template/.claude/scripts/' + name), name)
        for name in ('beyin_v3_embedded.py', 'beyin_v3_sohbet.py'):
            self.assertTrue((SCRIPTS / name).is_file(), name)
        self.assertFalse(updater.allowed('template/.claude/scripts/beyin_v3_sohbet2.py'))


if __name__ == '__main__':
    unittest.main()
