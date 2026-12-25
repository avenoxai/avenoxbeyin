"""Rebind must not mutate memory.sqlite3 or bound logs before lock, journal and drift checks.

In scripts/install_v3.py, rebind_index() and repair_bound_logs() previously ran outside
updater.locked(vault, state) and before the pending update-journal.json and plan_drift()
checks. If a concurrent writer modified a managed file during planning or a journal was
pending, install() raised "...; nothing was changed" after already rebinding memory.sqlite3
and its bound logs to the new vault path and leaving memory-before-rebind.sqlite3 behind.
"""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from v3_package_helpers import ROOT, inherited_env, isolated_env

INSTALLER = ROOT / 'scripts/install_v3.py'
CLI = ROOT / 'scripts/beyin_v3.py'
NOTE = '---\nid: rebind-drift-note\nkind: fact\nstatus: active\n---\nOrnek icerik: yerel kalir.\n'


def load_installer():
    spec = importlib.util.spec_from_file_location('install_v3_rebind_drift', INSTALLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def binding(state):
    with closing(sqlite3.connect(Path(state) / 'memory.sqlite3')) as db:
        return db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()[0]


class RebindDriftAtomicityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-rebind-drift-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.env = inherited_env(**isolated_env(self.base / 'home'), BEYIN_UPDATES_OFF='1')
        self.old = self.base / 'Ornek Beyin'
        self.new = self.base / 'Tasinan Beyin'
        self.state = self.base / 'state-disarida'
        (self.old / 'notes').mkdir(parents=True)
        (self.old / 'notes/kural.md').write_text(NOTE, encoding='utf-8')
        self.ok(INSTALLER, '--vault', self.old, '--state', self.state)
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'sync')

    def run_python(self, script, *args):
        return subprocess.run(
            [sys.executable, str(script), *map(str, args)],
            capture_output=True, text=True, encoding='utf-8',
            env=self.env, cwd=self.base, timeout=120,
        )

    def ok(self, script, *args):
        result = self.run_python(script, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def move(self):
        os.rename(self.old, self.new)

    def test_rebind_plan_drift_leaves_index_untouched(self):
        self.move()
        installer = load_installer()
        original_drift = installer.plan_drift

        def drifted(updater, vault, state, operations):
            found = original_drift(updater, vault, state, operations)
            return found or ['.beyin-version']

        with mock.patch.object(installer, 'plan_drift', side_effect=drifted):
            with self.assertRaisesRegex(ValueError, 'nothing was changed'):
                installer._install(self.new, self.state, version='3.99.0', rebind_state=True)

        self.assertEqual(binding(self.state), str(self.old))
        self.assertEqual(list(self.state.glob('memory-before-rebind*.sqlite3')), [])

    def test_rebind_pending_journal_leaves_index_untouched(self):
        self.move()
        journal_path = self.state / 'update-journal.json'
        journal_path.write_text(json.dumps({
            'schema': 1, 'vault': str(self.old), 'direction': 'update', 'operations': [],
        }), encoding='utf-8')
        installer = load_installer()

        with self.assertRaisesRegex(ValueError, 'Pending installation'):
            installer._install(self.new, self.state, version='3.99.0', rebind_state=True)

        self.assertEqual(binding(self.state), str(self.old))
        self.assertEqual(list(self.state.glob('memory-before-rebind*.sqlite3')), [])

    def test_rebind_succeeds_under_lock_when_no_drift(self):
        self.move()
        result = self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state')
        self.assertEqual(result['status'], 'installed')
        self.assertEqual(binding(self.state), str(self.new))
        self.assertTrue((self.state / 'memory-before-rebind.sqlite3').exists())
        self.ok(CLI, '--vault', self.new, '--state', self.state, 'doctor')


if __name__ == '__main__':
    unittest.main()
