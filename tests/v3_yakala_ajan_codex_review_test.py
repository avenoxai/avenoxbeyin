import contextlib
import ctypes
from itertools import product
import json
from pathlib import Path
from unittest.mock import Mock, patch

from tests.v3_yakala_ajan_test import AgentFiles, simulated, yakala

CONFIG_FILES = yakala._agent_codex_config_files
CODEX_HOME = yakala._agent_codex_home
MDM_PREFLIGHT = yakala._agent_codex_mdm_preflight
PREFLIGHT = yakala._agent_preflight

# Feature names from openai/codex rust-v0.155.1, codex-rs/features/src/lib.rs.
# Keep this independent of CODEX_DISABLED: a new required name needs a compatibility test.
FEATURES = ('apps', 'browser_use', 'browser_use_external', 'computer_use', 'goals',
            'image_generation', 'in_app_browser', 'multi_agent', 'multi_agent_v2',
            'plugins', 'remote_plugin', 'shell_tool', 'unified_exec', 'view_image')

def feature_table(disabled=False, removed=None):
    active = str(not disabled).lower()
    rows = [f'{name:<48}  {"removed" if name == removed else "stable":<17}  {active}' for name in FEATURES]
    rows += ['code_mode              under development  true',
             'code_mode_host         stable             true',
             'apply_patch_freeform   removed            false',
             'guardianv2.thread_context  under development false']
    return '\n'.join(rows) + '\n'

class CodexFeatureReviewTest(AgentFiles):
    def preflight(self, version='codex-cli 0.155.1', plain=None, effective=None, rc=0, mcp_enabled=False,
                  fail_mcp_disable=False, mcp=None, plugins='{"installed": [], "available": []}'):
        self.calls = []
        def run(argv, timeout, cwd=None):
            self.calls.append(argv)
            if argv[-1] == '--version':
                return 0, version, ''
            if argv[-2:] == ['features', 'list']:
                restricted = '--disable' in argv
                text = effective if restricted else plain
                return rc, feature_table(restricted) if text is None else text, ''
            if argv[-3:] == ['mcp', 'list', '--json']:
                enabled = mcp_enabled and (fail_mcp_disable or 'mcp_servers.local_mcp.enabled=false' not in argv)
                return 0, mcp or json.dumps([{'name': 'local_mcp', 'enabled': enabled},
                                             {'name': 'already_off', 'enabled': False}]), ''
            if argv[-3:] == ['plugin', 'list', '--json']:
                return 0, plugins, ''
            if argv[-2:] == ['exec', '--help']:
                return 0, '--ignore-rules --json --sandbox --skip-git-repo-check', ''
            if argv[-1] == '--help':
                return 0, '--disable --ask-for-approval --strict-config', ''
            self.fail('Preflight attempted an unexpected CLI invocation: ' + repr(argv))

        with patch.object(yakala, '_run', side_effect=run):
            return yakala._agent_preflight('codex', ['codex'], self.vault)

    def test_supported_and_ambiguous_versions(self):
        for version in ('codex-cli 0.155.1', 'codex-cli 0.163.0\r\n'):
            self.assertEqual(self.preflight(version), ())
            effective = [argv for argv in self.calls if 'features' in argv][-1]
            self.assertTrue(set(FEATURES) <= {b for a, b in zip(effective, effective[1:]) if a == '--disable'})
        for version in ('codex-cli 0.155.0', 'codex-cli 0.164.0-alpha.3', 'another CLI 0.160.0', '', '0.160.0'):
            self.assertRaises(ValueError, self.preflight, version)
            self.assertFalse(any('--disable' in argv for argv in self.calls))

    def test_missing_strict_config_support_stops_before_loading_a_profile(self):
        with patch.object(yakala, '_run', return_value=(0, '--disable --ask-for-approval', '')) as run:
            with self.assertRaisesRegex(ValueError, 'guvenlik bayraklarini'):
                yakala._agent_preflight('codex', ['codex'], self.vault)
        self.assertEqual(run.call_count, 1)

    def test_missing_removed_or_still_active_features(self):
        rows = feature_table(True).splitlines()
        for feature in FEATURES:
            others = [row for row in rows if row.split()[0] != feature]
            with self.subTest(missing=feature), self.assertRaisesRegex(ValueError, feature):
                self.preflight(plain='\n'.join(others))
            self.assertFalse(any('--disable' in argv for argv in self.calls))
            active = '\n'.join(others + [feature + ' stable true'])
            if feature == 'unified_exec':  # behind the shell_tool master gate
                self.assertEqual(self.preflight(effective=active), ())
            else:
                with self.subTest(active=feature), self.assertRaisesRegex(ValueError, feature):
                    self.preflight(effective=active)
                self.assertFalse(any('mcp' in argv or 'plugin' in argv for argv in self.calls))
        with self.assertRaises(ValueError):
            self.preflight(plain=feature_table(removed='view_image'))

    def test_bad_duplicate_unknown_stage_or_oversized_table_is_refused(self):
        for table in ('', '[]', 'name stage enabled', 'view_image stable yes',
                      feature_table() + 'view_image stable false\n',
                      feature_table() + 'future_feature future-stage false\n',
                      feature_table() + 'x' * (128 * 1024)):
            with self.subTest(table=table[:40]), self.assertRaises(ValueError):
                self.preflight(plain=table)
        self.assertRaises(ValueError, self.preflight, rc=1)

    def test_enabled_user_mcp_is_disabled_and_rechecked_for_this_run(self):
        self.assertEqual(self.preflight(mcp_enabled=True), ('local_mcp',))
        calls = [argv for argv in self.calls if argv[-3:] == ['mcp', 'list', '--json']]
        self.assertEqual(len(calls), 2)
        self.assertNotIn('mcp_servers.local_mcp.enabled=false', calls[0])
        self.assertIn('mcp_servers.local_mcp.enabled=false', calls[1])
        self.assertFalse(self.config_path.exists())
        for argv in (argv for argv in self.calls if argv[-1] == '--json'):
            self.assertLessEqual({'plugins', 'unified_exec', 'computer_use'}, set(argv))

    def test_unknown_inventories_an_enabled_plugin_and_an_unsafe_server_name_are_refused(self):
        plugin = '{"installed": [{"pluginId": "other@market", "enabled": true}], "available": []}'
        names = ('a.b', 'x y', 'yakala', '')
        for options in (*({'mcp': text} for text in ('{}', 'null', 'not json')),
                        *({'plugins': text} for text in ('[]', '{}', 'null', 'not json', plugin)),
                        *({'mcp': json.dumps([{'name': name, 'enabled': True}])} for name in names)):
            with self.subTest(**options), self.assertRaisesRegex(ValueError, '^Codex '):
                self.preflight(**options)

    def test_mcp_that_remains_enabled_is_still_rejected(self):
        self.assertRaisesRegex(ValueError, 'MCP sunuculari', self.preflight, mcp_enabled=True, fail_mcp_disable=True)

    def test_platform_and_view_matrix_keeps_tool_limits_and_compatible_filesystem_policy(self):
        self.configure('codex')
        _, job, _ = self.queued(url='https://example.com/post')
        names = set()
        platforms = (('nt', 'win32'), ('posix', 'linux'), ('posix', 'darwin'))
        for (os_name, platform), view in product(platforms, ('gizli', 'pencere')):
            with self.subTest(platform=platform, view=view), simulated(os_name, platform), \
                    patch.object(yakala, '_agent_window_supported', return_value=True), \
                    patch.object(yakala, '_agent_executable', return_value=['codex']):
                job['config']['gorunum'] = view
                argv = yakala._agent_command(self.vault, self.state, job, job['config'])
                profile = self.assert_codex_filesystem_policy(argv)
                if profile is not None:
                    names.add(profile)
                self.assertEqual(argv[argv.index('-a') + 1], 'never')
                self.assertLessEqual({'--strict-config', 'agents.enabled=false', 'mcp_servers.yakala.enabled=true',
                                      'mcp_servers.yakala.required=true', 'web_search="disabled"'}, set(argv))
                disabled = {b for a, b in zip(argv, argv[1:]) if a == '--disable'}
                self.assertLessEqual(set(FEATURES), disabled)
                self.assertEqual('exec' in argv, view == 'gizli')
                if view == 'pencere':
                    self.assertEqual(argv[-2], '--')
        # A name copied from the user's config must not contribute narrower read/write grants.
        self.assertEqual(len(names), 4)

class CodexPermissionReviewTest(AgentFiles):
    # Only Codex policy probes/argv use the simulated platform. State/card
    # writes must keep the host OS (Windows cannot open directories to fsync).
    def preflight(self, *args, **kwargs):
        with simulated('posix', 'linux'):
            return CodexFeatureReviewTest.preflight(self, *args, **kwargs)

    def job_preflight(self, *args, **kwargs):
        with simulated('posix', 'linux'):
            return PREFLIGHT(*args, **kwargs)

    def setUp(self):
        super().setUp()
        self.home = self.codex_home.return_value
        self.home.mkdir()
        self.sources = [(base / name, name != 'config.toml') for base in (self.home, Path(self.tmp.name) / 'etc/codex')
                        for name in ('config.toml', 'managed_config.toml', 'requirements.toml')]
        self.codex_config_files.return_value = tuple(self.sources)

    def write_config(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    @contextlib.contextmanager
    def config(self, path, text):
        self.write_config(path, text)
        try:
            yield
        finally:
            path.unlink()

    def test_allowlists_in_every_user_and_system_layer_abort_before_feature_probes(self):
        for path, _ in self.sources:
            for text in ('allowed_permission_profiles = [":workspace"]',
                         '"allowed_permission_profiles" = []',
                         "'allowed_permission_profiles' = [':read-only']",
                         '[requirements]\nallowed_permission_profiles = [":workspace"]',
                         '[profiles.work]\nallowed_permission_profiles = [":workspace"]',
                         'allowed_sandbox_modes = ["workspace-write"]',
                         '[allowed_permission_profiles]\n":read-only" = true',
                         '[[remote_sandbox_config]]\nhostname_patterns = ["build-*"]\n'
                         'allowed_sandbox_modes = ["read-only"]',
                         'remote_sandbox_config = {}'):
                with self.subTest(source=path.name, text=text), self.config(path, text):
                    with self.assertRaisesRegex(ValueError, 'ajan baslatilmadi') as caught:
                        self.preflight()
                    self.assertTrue(str(caught.exception).isascii())
                    self.assertEqual(len(self.calls), 1)  # --help only; no model/run commands

    def test_mcp_environment_only_exempts_plain_string_tables_outside_requirements(self):
        key = 'allowed_permission_profiles'
        value = f'{key} = "v"'
        allowed = [f'[mcp_servers.x.env]\n{value}', f'mcp_servers.x.env.imi = "hello"\nmcp_servers.x.env.{value}',
                   f'mcp_servers.x.env = {{ {value} }}', f'"mcp_servers"."x"."env"."{key}" = "v"',
                   f'[mcp_servers.env.env]\n{value}']
        denied = [f'[{table}]\n{value}' for table in ('mcp_servers.env', 'env', 'profiles.work.mcp_servers.x.env',
                                                       'mcp_servers.x.env.nested', 'mcp_servers.x.http_headers',
                                                       '[mcp_servers.x.env]')]
        denied += [f'mcp_servers = [{{ env = {{ {value} }} }}]', allowed[0] + '\n[mcp_servers.y]\n' + value,
                   allowed[0] + '\nport = 1', f'[mcp_servers.x.env]\n{key} = ["v"]']
        self.codex_config_files.return_value = (*self.sources, (self.home / 'work.config.toml', False))
        for path, managed in self.codex_config_files.return_value:
            for text in allowed + denied + ['default_permissions = ":workspace"', 'sandbox_mode = "workspace-write"']:
                with self.subTest(path=path.name, text=text), self.config(path, text):
                    if text in denied or (path.name == 'requirements.toml' if text in allowed else managed):
                        self.assertRaises(ValueError, self.preflight)
                    else:
                        self.assertEqual(self.preflight(), ())

    def test_missing_and_unrestricted_configs_preserve_the_existing_command_policy(self):
        self.assertEqual(self.preflight(), ())
        for path, _ in self.sources:
            self.write_config(path, '# allowed_permission_profiles = [":workspace"]\n'
                                    'model = "gpt-test"\n'
                                    'notice = "allowed_permission_profiles"\n'
                                    '[permissions.other.filesystem]\n":root" = "write"\n')
        before = {path: path.read_bytes() for path, _ in self.sources}
        self.assertEqual(self.preflight(), ())
        self.assertEqual({path: path.read_bytes() for path, _ in self.sources}, before)

    def test_bad_oversized_or_unreadable_config_is_not_treated_as_missing(self):
        path = self.sources[0][0]
        for data in (b'allowed_permission_profiles = [', b'\xff', b'#' * (1024 * 1024 + 1)):
            with self.subTest(data=data[:40]):
                path.write_bytes(data)
                self.assertRaisesRegex(ValueError, 'ajan baslatilmadi', self.preflight)
        path.unlink()
        path.mkdir()  # open fails on every OS, including privileged CI users
        self.assertRaisesRegex(ValueError, 'okunamadi', self.preflight)
        with patch.object(yakala.Path, 'open', side_effect=PermissionError('private path')):
            with self.assertRaisesRegex(ValueError, 'okunamadi') as caught:
                self.preflight()
        self.assertNotIn('private path', str(caught.exception))

    def test_managed_policy_stops_both_views_before_launch(self):
        self.write_config(self.sources[1][0], 'allowed_permission_profiles = [":workspace"]')
        help_text = '--disable --ask-for-approval --strict-config'
        blocked = Mock(side_effect=AssertionError('unexpected launch'))
        with patch.multiple(yakala, _agent_window_supported=lambda: True, _agent_executable=lambda *_: ['codex'],
                            _run=lambda *a, **k: (0, help_text, ''), _agent_preflight=self.job_preflight,
                            _agent_owned_process=blocked, _agent_run_window=blocked, _agent_prepare_runtime=blocked):
            for view in ('gizli', 'pencere'):
                self.configure('codex', gorunum=view)
                _, job, card = self.queued()
                yakala._agent_run_job(self.vault, self.state, job)
                meta = yakala.find_card(self.vault, card['id'], self.state)['meta']
                self.assertEqual(meta['durum'], 'onay-bekliyor')
                self.assertIn('allowed_permission_profiles', meta['ajan_notu'])
                self.assertTrue(meta['ajan_notu'].isascii())
        blocked.assert_not_called()

    def test_new_managed_policy_created_by_a_cli_probe_is_rechecked(self):
        inventory = yakala._agent_codex_inventory
        def list_inventory(*args, **kwargs):
            result = inventory(*args, **kwargs)
            self.write_config(self.sources[2][0], 'allowed_permission_profiles = [":workspace"]')
            return result
        with patch.object(yakala, '_agent_codex_inventory', side_effect=list_inventory):
            self.assertRaisesRegex(ValueError, 'allowed_permission_profiles', self.preflight)

    def test_managed_cloud_cache_is_refused_instead_of_guessing_its_schema(self):
        path = self.home / 'cloud-config-bundle-cache.json'
        for data in ('{"requirements_toml": "allowed_permission_profiles = []"}', '{invalid'):
            with self.subTest(data=data):
                path.write_text(data, encoding='utf-8')
                self.assertRaisesRegex(ValueError, 'ajan baslatilmadi', self.preflight)

    def test_relative_codex_home_does_not_replace_system_or_project_policies(self):
        with patch.dict(yakala.os.environ, CODEX_HOME='relative-home'), \
                patch.object(yakala, '_agent_codex_home', side_effect=CODEX_HOME), patch.object(yakala.os, 'scandir'):
            home = (self.vault / 'relative-home').resolve()
            self.assertEqual(CODEX_HOME(self.vault), home)
            paths = CONFIG_FILES(self.vault)
            for base in (home, Path('/etc/codex')):
                for name in ('config.toml', 'managed_config.toml', 'requirements.toml'):
                    self.assertIn((base / name, name != 'config.toml'), paths)
            for parent in (self.vault, *self.vault.parents):
                self.assertIn((parent / '.codex/config.toml', False), paths)

    def test_profile_fragment_is_discovered_and_unreadable_directory_aborts(self):
        self.write_config(self.home / 'work.config.toml', 'allowed_permission_profiles = []')
        scandir = yakala.os.scandir
        def scan(folder):
            # Exercise real discovery only inside this fixture, never /etc or
            # the host user's config directories.
            return scandir(folder if Path(folder) == self.home else self.home / 'missing')
        self.codex_config_files.side_effect = CONFIG_FILES
        with patch.object(yakala.os, 'scandir', side_effect=scan):
            self.assertRaisesRegex(ValueError, 'allowed_permission_profiles', self.preflight)
        with patch.object(yakala.os, 'scandir', side_effect=PermissionError('private directory')):
            with self.assertRaisesRegex(ValueError, 'konumlari okunamadi.*ajan baslatilmadi') as caught:
                self.preflight()
        self.assertTrue(str(caught.exception).isascii())
        self.assertNotIn('private directory', str(caught.exception))

    def test_macos_managed_preferences_are_refused_and_absence_is_accepted(self):
        for managed_key in ('none', 0, 1, 2, 3, 'unavailable'):
            library = Mock()
            library.CFStringCreateWithCString.return_value = 1
            library.CFPreferencesCopyAppValue.side_effect = [2 if index == managed_key else 0 for index in range(4)] * 2
            loaded = {'return_value': library}
            if managed_key == 'unavailable':
                loaded = {'side_effect': OSError('unavailable')}
            with self.subTest(managed_key=managed_key), simulated('posix', 'darwin'), \
                    patch.object(yakala, '_agent_codex_mdm_preflight', side_effect=MDM_PREFLIGHT), \
                    patch.object(ctypes, 'CDLL', **loaded):
                if managed_key == 'none':
                    self.assertEqual(CodexFeatureReviewTest.preflight(self), ())
                else:
                    with self.assertRaisesRegex(ValueError, 'macOS.*ajan baslatilmadi'):
                        CodexFeatureReviewTest.preflight(self)

class AgentClientOptionsReviewTest(AgentFiles):
    def test_only_shared_settings_survive_a_switch_but_queued_jobs_are_unchanged(self):
        binary = str(Path(self.tmp.name) / 'claude.exe')
        args = ['--model', 'haiku', '--effort', 'low']
        self.configure('claude', extra_args=args, executable=binary, timeout_seconds=180)
        yakala.configure_agent(self.vault, self.state, 'claude', network='acik')
        _, prior, _ = self.queued()
        self.assertEqual(prior['config']['extra_args'], args)
        yakala.configure_agent(self.vault, self.state, 'codex')
        config = yakala.agent_settings(self.vault, self.state)
        self.assertEqual((config['extra_args'], config['executable'], config['timeout_seconds']), ([], None, 180))
        self.assertEqual(yakala._agent_load_job(self.vault, self.state, prior['id'])['config'], prior['config'])
