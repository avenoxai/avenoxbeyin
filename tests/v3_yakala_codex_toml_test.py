import sys
import tomllib
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_yakala_ajan_test import AgentFiles, yakala

class CodexOverrideTomlTest(AgentFiles):
    def setUp(self):
        super().setUp()
        base = Path(self.tmp.name).resolve()
        # Non-BMP emoji in the vault root and state path; Turkish letters stay BMP.
        self.vault = base / 'Beyin \U0001F9E0 İçerik'
        self.vault.mkdir()
        self.state = base / 'durum \U0001F5C2'
        self.config_path = self.state / 'yakala' / 'ajan' / 'config.json'
        self.enterContext(patch.object(yakala, 'default_state', return_value=self.state))
        # Characters TOML basic strings must escape (quote, backslash, tab, DEL) next to a raw emoji.
        self.python = str(base / 'py "\\\t\x7f \U0001F40D' / 'python3')
        self.enterContext(patch.object(yakala, '_windows_python', return_value=self.python))

    def overrides(self, argv):
        pairs = (item.split('=', 1) for flag, item in zip(argv, argv[1:]) if flag == '-c')
        return {key: tomllib.loads('v = ' + value)['v'] for key, value in pairs}


    def test_codex_job_in_an_emoji_vault_gets_valid_toml_overrides_in_both_views(self):
        for view in ('gizli', 'pencere'):
            with self.subTest(view=view), patch.object(yakala, '_agent_window_supported', return_value=True), \
                    patch.object(yakala, '_agent_executable', return_value=['codex']):
                self.configure('codex', gorunum=view)
                _, job, _ = self.queued(url='https://example.com/' + view)
                argv = yakala._agent_command(self.vault, self.state, job, job['config'])
                self.assertEqual('exec' in argv, view == 'gizli')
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
