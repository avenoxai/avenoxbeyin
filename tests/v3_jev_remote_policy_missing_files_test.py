""".beyin-remote.json local_only_files entries that match no note are reported, not silently ok.

A file entry matches one exact path. After a note is renamed, or when a folder is written
under local_only_files, the entry keeps nothing local; `jev status` and doctor must say so,
as they already do for folders. It stays a warning: the policy is still applied as written.
Synthetic vaults only, no network.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from v3_package_helpers import isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_jev as advisor

POLICY = '.beyin-remote.json'


def load_entry():
    spec = importlib.util.spec_from_file_location('v3_remote_policy_missing_entry', ROOT / 'scripts/beyin_entry.py')
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    return entry


class RemotePolicyMissingFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        for source in ('Notlar/Taslak v2.md', 'Kartal/brief.md', 'Acik/open.md', 'Kök.md'):
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('Synthetic note.', encoding='utf-8')

    def policy(self, value):
        (self.vault / POLICY).write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')

    def test_cli_status_and_doctor_report_file_entries_that_match_nothing(self):
        # A renamed note and a folder written as a file entry, next to two entries that do match.
        self.policy({'local_only_files': ['Notlar/Taslak.md', 'Kartal', 'acik/OPEN.md', 'kök.md']})
        env = isolated_env(self.root / 'home')
        state = self.root / 'state'

        def cli(*arguments):
            output = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', state, *arguments],
                                ROOT, env)
            self.assertEqual(output.returncode, 0, output.stderr)
            return json.loads(output.stdout)

        cli('jev', 'shadow')
        status = cli('jev', 'status')
        policy = status['remote_policy']
        self.assertEqual(policy['status'], 'ok')  # a warning, never a block
        self.assertEqual(policy['missing_files'], ['Notlar/Taslak.md', 'Kartal'])
        self.assertEqual(policy['files_naming_folders'], ['Kartal'])
        self.assertEqual(cli('doctor')['jev']['remote_policy']['missing_files'], ['Notlar/Taslak.md', 'Kartal'])
        self.assertIn('Yalniz yerelde kalan (.beyin-remote.json): 0 klasor, 4 dosya; bulunamayan: 2.',
                      load_entry().jev_lines(status))

    def test_matching_follows_the_send_time_folding(self):
        # Case, Turkish i, NFD spelling and backslashes name the same note as at send time.
        self.policy({'local_only_files': ['NOTLAR/taslak V2.md', 'kartal\\BRİEF.md',
                                          'Kök.md'],
                     'local_only_folders': ['Acik']})
        status = advisor.remote_policy_status(self.vault)
        self.assertEqual((status['missing_files'], status['files_naming_folders']), ([], []))
        self.assertEqual(status['missing_folders'], [])

    def test_a_folder_on_the_path_is_not_a_file(self):
        # Notlar/Taslak v2.md/x.md walks through a file; Notlar names a folder; Yok is nowhere.
        self.policy({'local_only_files': ['Notlar/Taslak v2.md/x.md', 'Notlar', 'Yok/x.md']})
        status = advisor.remote_policy_status(self.vault)
        self.assertEqual(status['missing_files'], ['Notlar/Taslak v2.md/x.md', 'Notlar', 'Yok/x.md'])
        self.assertEqual(status['files_naming_folders'], ['Notlar'])

    def test_an_entry_written_through_a_link_is_missing(self):
        # Sync never indexes a note under a link spelling and the gate does not resolve entries,
        # so an entry through a folder link or naming a file link keeps nothing local.
        try:
            os.symlink('Notlar', self.vault / 'Takma', target_is_directory=True)
            os.symlink('Kök.md', self.vault / 'kisayol.md')
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        self.policy({'local_only_files': ['Takma/Taslak v2.md', 'kisayol.md', 'Takma', 'Notlar/Taslak v2.md']})
        env = isolated_env(self.root / 'home')
        state = self.root / 'state'
        for arguments in (('sync',), ('jev', 'shadow'), ('jev', 'status')):
            output = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', state, *arguments],
                                ROOT, env)
            self.assertEqual(output.returncode, 0, output.stderr)
        policy = json.loads(output.stdout)['remote_policy']
        self.assertEqual(policy['status'], 'ok')
        self.assertEqual(policy['missing_files'], ['Takma/Taslak v2.md', 'kisayol.md', 'Takma'])
        self.assertEqual(policy['files_naming_folders'], [])
        # The gate agrees: none of the link spellings keeps a note local, the real path does.
        store = runtime.MemoryStore(state, self.vault)
        self.addCleanup(store.close)
        records = {record['source']: record for record in store._records()}
        self.assertNotIn('Takma/Taslak v2.md', records)
        self.assertNotIn('kisayol.md', records)
        gate = advisor.remote_gate(store)
        self.assertFalse(gate(records['Notlar/Taslak v2.md']))
        self.assertTrue(gate(records['Kök.md']))

    def test_nothing_missing_keeps_the_human_line(self):
        self.policy({'local_only_files': ['Kök.md']})
        status = advisor.remote_policy_status(self.vault)
        self.assertEqual(status['missing_files'], [])
        self.assertIn('Yalniz yerelde kalan (.beyin-remote.json): 0 klasor, 1 dosya.',
                      load_entry().jev_lines(dict(remote_policy=status)))


if __name__ == '__main__':
    unittest.main()
