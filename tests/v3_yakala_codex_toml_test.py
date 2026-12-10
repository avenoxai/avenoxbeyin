"""Codex `-c key=value` overrides must be TOML values for every legal path.

Codex parses the right side of each `-c` as TOML and falls back to a plain string when
that fails, so a non-TOML array silently becomes the wrong type and the whole config is
rejected. Vault names with emoji (outside the Basic Multilingual Plane) are common in
Obsidian; ASCII JSON writes them as UTF-16 surrogate escapes, which TOML forbids.
No agent CLI, model or network is used: only the argv builder runs.
Run from the repository root: python -m unittest discover -s tests -p v3_yakala_codex_toml_test.py -v
"""
import sys
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_yakala_ajan_test import AgentFiles, yakala  # noqa: E402


class CodexOverrideTomlTest(AgentFiles):
    def setUp(self):
        super().setUp()
        base = Path(self.tmp.name).resolve()
        # Non-BMP emoji in the vault root and state path; Turkish letters stay BMP.
        self.vault = base / 'Beyin \U0001F9E0 İçerik'
        self.vault.mkdir()
        self.state = base / 'durum \U0001F5C2'
        self.config_path = self.state / 'yakala' / 'ajan' / 'config.json'
        local_state = patch.object(yakala, 'default_state', return_value=self.state)
        local_state.start()
        self.addCleanup(local_state.stop)
        # Characters TOML basic strings must escape (quote, backslash, tab, DEL) next to a raw emoji.
        self.python = str(base / 'py "\\\t\x7f \U0001F40D' / 'python3')
        python = patch.object(yakala, '_windows_python', return_value=self.python)
        python.start()
        self.addCleanup(python.stop)

    def overrides(self, argv):
        parsed = {}
        for flag, item in zip(argv, argv[1:]):
            if flag != '-c':
                continue
            key, value = item.split('=', 1)
            try:
                parsed[key] = tomllib.loads('v = ' + value)['v']
            except tomllib.TOMLDecodeError as exc:
                self.fail(f'-c {key} is not a TOML value: {exc}: {value!r}')
        return parsed

    def assert_bridge(self, argv, job):
        parsed = self.overrides(argv)
        self.assertEqual(parsed['mcp_servers.yakala.command'], self.python)
        self.assertEqual(parsed['mcp_servers.yakala.args'],
                         [str(Path(yakala.__file__).resolve()), '_ajan-mcp', '--vault', str(self.vault),
                          '--state', str(self.state), '--job', job['id']])
        self.assertIs(parsed['mcp_servers.yakala.enabled'], True)
        self.assertIs(parsed['mcp_servers.yakala.required'], True)
        self.assertEqual(parsed['mcp_servers.yakala.tool_timeout_sec'], 60)
        self.assertIs(parsed['features.shell_tool'], False)
        self.assertEqual(parsed['web_search'], 'disabled')

    def test_hidden_codex_job_in_an_emoji_vault_gets_valid_toml_overrides(self):
        self.configure('codex')
        _, job, _ = self.queued(url='https://example.com/post')
        with patch.object(yakala, '_agent_executable', return_value=['codex']):
            argv = yakala._agent_command(self.vault, self.state, job, job['config'])
        self.assertIn('exec', argv)
        self.assert_bridge(argv, job)

    def test_window_codex_job_in_an_emoji_vault_gets_valid_toml_overrides(self):
        with patch.object(yakala, '_agent_window_supported', return_value=True):
            self.configure('codex')
            yakala.configure_agent(self.vault, self.state, 'codex', view='pencere')
            _, job, _ = self.queued(url='https://example.com/post')
            with patch.object(yakala, '_agent_executable', return_value=['codex']):
                argv = yakala._agent_command(self.vault, self.state, job, job['config'])
        self.assertNotIn('exec', argv)
        self.assert_bridge(argv, job)


if __name__ == '__main__':
    unittest.main()
