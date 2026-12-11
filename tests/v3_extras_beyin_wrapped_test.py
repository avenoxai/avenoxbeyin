"""Offline regressions for the optional Beyin Wrapped skill."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from tests.v3_package_helpers import isolated_env


EXTRACTOR = Path(__file__).resolve().parents[1] / 'extras/beyin-wrapped/extract_stats.py'


class BeyinWrappedTest(unittest.TestCase):
    def test_stdout_json_under_legacy_windows_encoding(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            vault.mkdir()
            env = isolated_env(Path(tmp) / 'home')
            env['PYTHONIOENCODING'] = 'cp1252'
            result = subprocess.run(
                [sys.executable, str(EXTRACTOR), '--vault', str(vault)],
                env=env, capture_output=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr.decode('ascii', errors='replace'))
            self.assertEqual(json.loads(result.stdout)['user']['name'], 'Kullanıcı')

    def test_rendered_path_under_legacy_windows_encoding(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            vault.mkdir()
            report = vault / 'Şifre.html'
            env = isolated_env(Path(tmp) / 'home')
            env['PYTHONIOENCODING'] = 'cp1252'
            result = subprocess.run(
                [sys.executable, str(EXTRACTOR), '--vault', str(vault), '--render-html', str(report)],
                env=env, capture_output=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr.decode('ascii', errors='replace'))
            path = result.stdout.decode('utf-8').strip().removeprefix('RENDERED_HTML: ')
            self.assertEqual(Path(path).resolve(), report.resolve())
            self.assertTrue(report.is_file())

    def test_sqlite_usage_in_home_with_uri_reserved_character(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home#test'
            vault = Path(tmp) / 'vault'
            vault.mkdir()
            for database, statements in (
                (home / '.local/share/opencode/opencode.db', (
                    'CREATE TABLE session (model, tokens_input, tokens_output, '
                    'tokens_cache_read, tokens_cache_write, time_created)',
                    "INSERT INTO session VALUES ('opencode-test', 2, 3, 4, 5, NULL)",
                )),
                (home / '.omp/agent/agent.db', (
                    'CREATE TABLE client_usage (model, requests, input_tokens, output_tokens, '
                    'cache_read_tokens, cache_write_tokens, recorded_at)',
                    "INSERT INTO client_usage VALUES ('omp-test', 1, 6, 7, 8, 9, NULL)",
                )),
            ):
                database.parent.mkdir(parents=True)
                connection = sqlite3.connect(database)
                try:
                    with connection:
                        for statement in statements:
                            connection.execute(statement)
                finally:
                    connection.close()

            result = subprocess.run(
                [sys.executable, str(EXTRACTOR), '--vault', str(vault), '--days', '0'],
                env=isolated_env(home), capture_output=True, timeout=30, check=True,
            )
            stats = json.loads(result.stdout)['stats']
            self.assertEqual((stats['tokens_in'], stats['tokens_out'], stats['tokens_cache']),
                             (8, 10, 26))
