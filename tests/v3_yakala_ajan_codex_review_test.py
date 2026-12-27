"""How the agent's client is started: arguments, preflight, Codex policies, the window view and its answers.

No agent CLI or model runs. scripts and settings of the host are never read.
"""
import contextlib
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib
import types
import unittest
from unittest.mock import Mock, patch
import uuid

from v3_package_helpers import inherited_env
from v3_yakala_ajan_test import AgentFiles, simulated, yakala


# The fixture replaces these for its tests; a test about one of them calls the real function.
CONFIG_FILES = yakala._agent_codex_config_files
CODEX_HOME = yakala._agent_codex_home
MDM_PREFLIGHT = yakala._agent_codex_mdm_preflight
PREFLIGHT = yakala._agent_preflight
NO_PLUGINS = '{"installed": [], "available": []}'


# Feature names from openai/codex rust-v0.155.1, codex-rs/features/src/lib.rs.
# Keep this independent of CODEX_DISABLED: a new required name needs a compatibility test.
FEATURES = ('apps', 'browser_use', 'browser_use_external', 'computer_use', 'goals',
            'image_generation', 'in_app_browser', 'multi_agent', 'multi_agent_v2',
            'plugins', 'remote_plugin', 'shell_tool', 'unified_exec', 'view_image')


def feature_table(disabled=False):
    rows = [f'{name:<48}  {"stable":<17}  {str(not disabled).lower()}' for name in FEATURES]
    # Codex includes removed features and stages containing spaces. Unrelated rows are legal.
    rows += ['code_mode              under development  true',
             'code_mode_host         stable             true',
             'apply_patch_freeform   removed            false',
             'guardianv2.thread_context  under development false']
    return '\n'.join(rows) + '\n'


class ClientFiles(AgentFiles):
    def command(self, job, executable=('codex',)):
        with patch.object(yakala, '_agent_executable', return_value=list(executable)):
            return yakala._agent_command(self.vault, self.state, job, job['config'])

    def preflight(self, version='codex-cli 0.155.1', plain=None, effective=None, rc=0,
                  mcp_enabled=False, fail_mcp_disable=False, mcp=None, plugins=NO_PLUGINS):
        self.calls = []

        def run(argv, timeout, cwd=None):
            self.calls.append((argv, timeout, cwd))
            if argv[-1] == '--version':
                return 0, version, ''
            if argv[-2:] == ['features', 'list']:
                restricted = '--disable' in argv
                text = effective if restricted else plain
                return rc, feature_table(restricted) if text is None else text, ''
            if argv[-3:] == ['mcp', 'list', '--json']:
                if mcp is not None:
                    return 0, mcp, ''
                enabled = mcp_enabled and (fail_mcp_disable or
                                           'mcp_servers.local_mcp.enabled=false' not in argv)
                return 0, json.dumps([{'name': 'local_mcp', 'enabled': enabled},
                                      {'name': 'old', 'enabled': False}]), ''
            if argv[-3:] == ['plugin', 'list', '--json']:
                # The user's plugin can be enabled, but --disable plugins applies to this run.
                return 0, plugins, ''
            if argv[-2:] == ['exec', '--help']:
                return 0, '--ignore-rules --json --sandbox --skip-git-repo-check', ''
            if argv[-1] == '--help':
                return 0, '--disable --ask-for-approval --strict-config', ''
            self.fail('Preflight attempted an unexpected CLI invocation: ' + repr(argv))

        with patch.object(yakala, '_run', side_effect=run):
            return yakala._agent_preflight('codex', ['codex'], self.vault)


class CodexFeatureReviewTest(ClientFiles):
    def test_supported_versions_discover_then_disable_without_json_or_model_calls(self):
        for version in ('codex-cli 0.155.1', 'codex-cli 0.160.0\r\n', 'codex-cli 0.163.0'):
            with self.subTest(version=version):
                self.assertEqual(self.preflight(version), ())
                calls = [entry[0] for entry in self.calls]
                tables = [argv for argv in calls if 'features' in argv]
                self.assertEqual(tables[0], ['codex', 'features', 'list'])
                self.assertEqual(len(tables), 2)
                self.assertNotIn('--json', tables[1])
                self.assertNotIn('code_mode', tables[1])
                self.assertNotIn('code_mode_host', tables[1])
                self.assertIn('agents.enabled=false', tables[1])
                for feature in FEATURES:
                    self.assertIn(['--disable', feature],
                                  [tables[1][i:i + 2] for i in range(len(tables[1]))])
                self.assertTrue(all(cwd == str(self.vault) and timeout == 15
                                    for _, timeout, cwd in self.calls))
                self.assertTrue(all('--help' in argv or '--version' in argv or 'list' in argv
                                    for argv in calls))

    def test_unsupported_or_ambiguous_version_stops_before_feature_flags(self):
        for version in ('codex-cli 0.155.0', 'codex-cli 0.154.2', 'codex-cli 0.160.0-alpha.1',
                        'codex-cli 0.164.0-alpha.3',
                        'another CLI 0.160.0', '2.1.302 (Claude Code)', '', '0.160.0'):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, 'Codex 0.155.1'):
                self.preflight(version)
            self.assertFalse(any('--disable' in argv for argv, _, _ in self.calls))

    def test_missing_strict_config_support_stops_before_loading_a_profile(self):
        with patch.object(yakala, '_run', return_value=(0, '--disable --ask-for-approval', '')) as run:
            with self.assertRaisesRegex(ValueError, 'guvenlik bayraklarini'):
                yakala._agent_preflight('codex', ['codex'], self.vault)
        self.assertEqual(run.call_count, 1)

    def test_every_required_feature_must_be_present_even_if_all_others_are_off(self):
        for feature in FEATURES:
            table = '\n'.join(row for row in feature_table(True).splitlines()
                              if row.split()[0] != feature)
            with self.subTest(feature=feature), self.assertRaisesRegex(ValueError, feature):
                self.preflight(plain=table)
            self.assertFalse(any('--disable' in argv for argv, _, _ in self.calls))

    def test_effective_independent_capability_must_really_be_false_after_disable(self):
        for feature in FEATURES:
            if feature == 'unified_exec':  # independently tested behind the shell_tool master gate
                continue
            rows = feature_table(True).splitlines()
            table = '\n'.join(row.rsplit('false', 1)[0] + 'true'
                              if row.split()[0] == feature else row for row in rows)
            with self.subTest(feature=feature), self.assertRaisesRegex(ValueError, feature):
                self.preflight(effective=table)
            self.assertFalse(any('plugin' in argv or 'mcp' in argv for argv, _, _ in self.calls))

    def test_forced_unified_exec_selector_is_accepted_only_behind_disabled_shell_tool(self):
        def table(enabled):
            return '\n'.join(row.rsplit('false', 1)[0] + 'true' if row.split()[0] in enabled else row
                              for row in feature_table(True).splitlines())
        self.assertEqual(self.preflight(effective=table({'unified_exec'})), ())
        with self.assertRaisesRegex(ValueError, 'shell_tool'):
            self.preflight(effective=table({'unified_exec', 'shell_tool'}))

    def test_required_removed_flag_is_refused_even_when_cli_accepts_it(self):
        table = '\n'.join(line.replace('stable', 'removed') if line.startswith('view_image') else line
                          for line in feature_table(True).splitlines())
        self.assertIn('removed', next(line for line in table.splitlines() if line.startswith('view_image')))
        with self.assertRaisesRegex(ValueError, 'kaldirilmis: view_image'):
            self.preflight(plain=table)

    def test_bad_duplicate_unknown_stage_or_oversized_table_is_refused(self):
        for table in ('', '[]', 'name stage enabled', 'view_image stable yes',
                      feature_table() + 'view_image stable false\n',
                      feature_table() + 'future_feature future-stage false\n',
                      feature_table() + 'x' * (128 * 1024)):
            with self.subTest(table=table[:40]), self.assertRaises(ValueError):
                self.preflight(plain=table)
        with self.assertRaises(ValueError):
            self.preflight(rc=1)

    def test_feature_probe_timeout_is_propagated_without_cli_fallback(self):
        with patch.object(yakala, '_run', side_effect=subprocess.TimeoutExpired('codex features list', 15)):
            with self.assertRaises(subprocess.TimeoutExpired):
                yakala._agent_codex_features(['codex'], self.vault)

    def test_enabled_user_mcp_is_disabled_and_rechecked_for_this_run(self):
        self.assertEqual(self.preflight(mcp_enabled=True), ('local_mcp',))
        calls = [argv for argv, _, _ in self.calls if argv[-3:] == ['mcp', 'list', '--json']]
        self.assertEqual(len(calls), 2)
        self.assertNotIn('mcp_servers.local_mcp.enabled=false', calls[0])
        self.assertIn('mcp_servers.local_mcp.enabled=false', calls[1])
        for argv in calls:
            for feature in ('plugins', 'unified_exec', 'computer_use'):
                self.assertIn(feature, argv)
        self.assertFalse(self.config_path.exists())

    def test_mcp_that_remains_enabled_is_still_rejected(self):
        with self.assertRaisesRegex(ValueError, 'MCP sunuculari'):
            self.preflight(mcp_enabled=True, fail_mcp_disable=True)

    def test_unsafe_mcp_names_and_unknown_or_enabled_inventories_are_refused(self):
        for name in ('a.b', 'x y', 'yakala', ''):  # refused, not quoted
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.preflight(mcp=json.dumps([{'name': name, 'enabled': True}]))
        for mcp in ('{}', 'null', 'not json'):
            with self.subTest(mcp=mcp), self.assertRaises(ValueError):
                self.preflight(mcp=mcp)
        for plugins in ('[]', '{}', 'null', 'not json',
                        '{"installed": [{"pluginId": "other@market", "enabled": true}], "available": []}'):
            with self.subTest(plugins=plugins), self.assertRaises(ValueError):
                self.preflight(plugins=plugins)

    def test_platform_and_view_matrix_keeps_tool_limits_and_compatible_filesystem_policy(self):
        self.configure('codex')
        _, job, _ = self.queued(url='https://example.com/post')
        job['codex_mcp_off'] = ['node_repl', 'other']
        names = set()
        for os_name, platform, view in (
                (name, platform, view)
                for name, platform in (('nt', 'win32'), ('posix', 'linux'), ('posix', 'darwin'))
                for view in ('gizli', 'pencere')):
            with self.subTest(platform=platform, view=view), simulated(os_name, platform), \
                    patch.object(yakala, '_agent_window_supported', return_value=True):
                job['config']['gorunum'] = view
                argv = self.command(job)
                self.assertIn('--strict-config', argv)
                profile = self.assert_codex_filesystem_policy(argv)
                if profile is not None:
                    names.add(profile)
                self.assertEqual(argv[argv.index('-a') + 1], 'never')
                self.assertIn('agents.enabled=false', argv)
                for feature in {*FEATURES, *yakala.CODEX_DISABLED}:
                    self.assertIn(['--disable', feature], [argv[i:i + 2] for i in range(len(argv))])
                self.assertIn('mcp_servers.yakala.enabled=true', argv)
                self.assertIn('mcp_servers.yakala.required=true', argv)
                self.assertIn('web_search="disabled"', argv)
                self.assertNotIn('apply_patch_freeform', argv)  # removed, not a security switch
                self.assertNotIn('code_mode', argv)
                self.assertNotIn('code_mode_host', argv)
                for name in job['codex_mcp_off']:
                    self.assertIn('mcp_servers.' + name + '.enabled=false', argv)
                self.assertEqual('exec' in argv, view == 'gizli')
                if view == 'pencere':
                    self.assertEqual(argv[-2], '--')
                else:
                    self.assertLess(argv.index('mcp_servers.node_repl.enabled=false'), argv.index('exec'))
        # A name copied from the user's config must not contribute narrower read/write grants.
        self.assertEqual(len(names), 4)


class CodexPermissionReviewTest(ClientFiles):
    def preflight(self, *args, **kwargs):
        with simulated('posix', 'linux'):
            return super().preflight(*args, **kwargs)

    def job_preflight(self, *args, **kwargs):
        # Only the policy probe sees the simulated system: state and card writes need the real one.
        with simulated('posix', 'linux'):
            return PREFLIGHT(*args, **kwargs)

    def setUp(self):
        super().setUp()
        self.home = self.codex_home.return_value
        self.home.mkdir()
        self.sources = [(self.home / name, name != 'config.toml')
                        for name in ('config.toml', 'managed_config.toml', 'requirements.toml')]
        self.sources += [(Path(self.tmp.name) / 'etc' / 'codex' / name, name != 'config.toml')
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

    def test_managed_mcp_env_names_are_not_policy_keys(self):
        self.write_config(self.sources[1][0], '[mcp_servers.example]\ncommand = "example"\n'
                                             '[mcp_servers.example.env]\n'
                                             'default_permissions = ":read-only"\n'
                                             'sandbox_mode = "read-only"\n'
                                             'allowed_permission_profiles = "value"\n'
                                             'allowed_sandbox_modes = "value"\n'
                                             'remote_sandbox_config = "value"\n')
        self.assertEqual(self.preflight(), ())

    def test_mcp_env_exception_keeps_uncertain_locations_and_types_closed(self):
        for path, text in (
                (self.sources[1][0], '[mcp_servers.example.env]\ndefault_permissions = [":read-only"]'),
                (self.sources[1][0], '[mcp_servers.example]\nsandbox_mode = "workspace-write"\n'
                                     '[mcp_servers.example.env]\ndefault_permissions = ":read-only"'),
                (self.sources[1][0], '[mcp_servers.example.env]\ndefault_permissions = ":read-only"\n'
                                     'port = 1'),
                (self.sources[1][0], '[[mcp_servers.example]]\nenv.default_permissions = ":read-only"'),
                (self.sources[1][0], '[unknown.mcp_servers.example.env]\ndefault_permissions = ":read-only"'),
                (self.sources[2][0], '[mcp_servers.example.env]\ndefault_permissions = ":read-only"'),
                (self.sources[1][0], '[profiles.work]\nsandbox_mode = "workspace-write"')):
            with self.subTest(source=path.name, text=text), self.config(path, text), \
                    self.assertRaisesRegex(ValueError, 'ajan baslatilmadi'):
                self.preflight()

    def test_mcp_env_exception_covers_only_the_top_level_string_table_in_every_config_layer(self):
        name = 'allowed_permission_profiles'  # a policy key in unmanaged layers too
        environment = (f'[mcp_servers.x.env]\n{name} = "v"', f'mcp_servers.x.env = {{ {name} = "v" }}',
                       f'mcp_servers.x.env.{name} = "v"', f'"mcp_servers"."x"."env"."{name}" = "v"',
                       f'[mcp_servers.env.env]\n{name} = "v"')
        policy = (f'[mcp_servers.env]\n{name} = "v"',  # a server called env is not an env table
                  f'[env]\n{name} = "v"',
                  f'[profiles.work.mcp_servers.x.env]\n{name} = "v"',
                  f'[mcp_servers.x.env.nested]\n{name} = "v"',
                  f'[mcp_servers.x.http_headers]\n{name} = "v"',
                  f'mcp_servers = [{{ env = {{ {name} = "v" }} }}]',
                  f'[[mcp_servers.x.env]]\n{name} = "v"',
                  f'[mcp_servers.x.env]\n{name} = "v"\n[mcp_servers.y]\n{name} = "v"')
        fragment = (self.home / 'work.config.toml', False)
        self.codex_config_files.return_value = (*self.sources, fragment)
        for path, _ in (*self.sources, fragment):
            for text in (*environment, *policy):
                with self.subTest(source='/'.join(path.parts[-2:]), text=text), self.config(path, text):
                    if text in environment and path.name != 'requirements.toml':
                        self.assertEqual(self.preflight(), ())
                    else:
                        with self.assertRaisesRegex(ValueError, name + '.*ajan baslatilmadi'):
                            self.preflight()

    def test_managed_default_selectors_are_refused_but_user_legacy_defaults_still_work(self):
        for key, value in (('default_permissions', '":workspace"'), ('sandbox_mode', '"workspace-write"')):
            for path, managed in self.sources:
                with self.subTest(key=key, managed=managed), self.config(path, key + ' = ' + value):
                    if managed:
                        with self.assertRaisesRegex(ValueError, key):
                            self.preflight()
                    else:
                        self.assertEqual(self.preflight(), ())

    def test_missing_and_unrestricted_configs_are_accepted_and_left_alone(self):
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
                with self.assertRaisesRegex(ValueError, 'ajan baslatilmadi'):
                    self.preflight()
        path.unlink()
        path.mkdir()  # open fails on every OS, including privileged CI users
        with self.assertRaisesRegex(ValueError, 'okunamadi'):
            self.preflight()
        with patch.object(yakala.Path, 'open', side_effect=PermissionError('private path')):
            with self.assertRaisesRegex(ValueError, 'okunamadi') as caught:
                self.preflight()
        self.assertNotIn('private path', str(caught.exception))

    def test_both_views_stop_the_job_and_leave_an_ascii_explanation_on_the_card(self):
        self.write_config(self.sources[1][0], 'allowed_permission_profiles = [":workspace"]')
        for view in ('gizli', 'pencere'):
            with self.subTest(view=view), \
                    patch.object(yakala, '_agent_window_supported', return_value=True), \
                    patch.object(yakala, '_agent_executable', return_value=['codex']), \
                    patch.object(yakala, '_run', return_value=(0, '--disable --ask-for-approval --strict-config', '')), \
                    patch.object(yakala, '_agent_preflight', side_effect=self.job_preflight), \
                    patch.object(yakala, '_agent_command') as command, \
                    patch.object(yakala, '_agent_prepare_runtime') as runtime, \
                    patch.object(yakala, '_agent_owned_process') as launch, \
                    patch.object(yakala, '_agent_run_window') as window:
                self.configure('codex', gorunum=view)
                _, job, original = self.queued()
                yakala._agent_run_job(self.vault, self.state, job)
                command.assert_not_called()
                runtime.assert_not_called()
                launch.assert_not_called()
                window.assert_not_called()
                stored = yakala._agent_load_job(self.vault, self.state, job['id'])
                card = yakala.find_card(self.vault, original['id'], self.state)
                self.assertEqual(stored['state'], 'approval_required')
                self.assertEqual(card['meta']['durum'], 'onay-bekliyor')
                self.assertIn('allowed_permission_profiles', card['meta']['ajan_notu'])
                self.assertTrue(card['meta']['ajan_notu'].isascii())

    def test_windows_does_not_read_the_profile_policy_and_keeps_read_only(self):
        self.write_config(self.sources[1][0], 'allowed_permission_profiles = [":workspace"]')
        with simulated('nt'):
            self.assertEqual(super().preflight(), ())
            self.assertEqual(yakala._agent_codex_permissions(), ['-s', 'read-only'])
        self.codex_config_files.assert_not_called()

    def test_new_managed_policy_created_by_a_cli_probe_is_rechecked(self):
        inventory = yakala._agent_codex_inventory

        def list_inventory(*args, **kwargs):
            result = inventory(*args, **kwargs)
            self.write_config(self.sources[2][0], 'allowed_permission_profiles = [":workspace"]')
            return result

        with patch.object(yakala, '_agent_codex_inventory', side_effect=list_inventory):
            with self.assertRaisesRegex(ValueError, 'allowed_permission_profiles'):
                self.preflight()

    def test_managed_cloud_cache_is_refused_instead_of_guessing_its_schema(self):
        path = self.home / 'cloud-config-bundle-cache.json'
        for data in ('{"requirements_toml": "allowed_permission_profiles = []"}', '{invalid'):
            with self.subTest(data=data):
                path.write_text(data, encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'ajan baslatilmadi'):
                    self.preflight()

    def test_codex_home_and_config_layer_discovery(self):
        system = Path('/etc/codex')
        for env_home in (str(self.home), 'relative-home', '~/custom-codex'):
            with self.subTest(home=env_home), \
                    patch.dict(yakala.os.environ, CODEX_HOME=env_home), \
                    patch.object(yakala.Path, 'home', return_value=self.home.parent), \
                    patch.object(yakala, '_agent_codex_home', side_effect=CODEX_HOME), \
                    patch.object(yakala.os, 'scandir') as scan:
                scan.return_value.__enter__.return_value = ()
                expected = (self.vault / Path(env_home).expanduser()).resolve()
                self.assertEqual(CODEX_HOME(self.vault), expected)
                paths = CONFIG_FILES(self.vault)
                for name in ('config.toml', 'managed_config.toml', 'requirements.toml'):
                    self.assertIn((expected / name, name != 'config.toml'), paths)
                    self.assertIn((system / name, name != 'config.toml'), paths)
                for parent in (self.vault, *self.vault.parents):
                    self.assertIn((parent / '.codex' / 'config.toml', False), paths)
        with patch.dict(yakala.os.environ), patch.object(yakala.Path, 'home', return_value=self.home.parent):
            yakala.os.environ.pop('CODEX_HOME', None)
            self.assertEqual(CODEX_HOME(self.vault), (self.home.parent / '.codex').resolve())

    def test_profile_fragment_is_discovered_and_unreadable_directory_aborts(self):
        self.write_config(self.home / 'work.config.toml', 'allowed_permission_profiles = []')
        scandir = yakala.os.scandir

        def scan(folder):
            # Exercise real discovery only inside this fixture, never /etc or
            # the host user's config directories.
            return scandir(folder if Path(folder) == self.home else self.home / 'missing')

        self.codex_config_files.side_effect = CONFIG_FILES
        with patch.object(yakala.os, 'scandir', side_effect=scan):
            with self.assertRaisesRegex(ValueError, 'allowed_permission_profiles'):
                self.preflight()
        with patch.object(yakala.os, 'scandir', side_effect=PermissionError('private directory')):
            with self.assertRaisesRegex(ValueError, 'konumlari okunamadi.*ajan baslatilmadi') as caught:
                self.preflight()
        self.assertTrue(str(caught.exception).isascii())
        self.assertNotIn('private directory', str(caught.exception))

    def test_macos_managed_preferences_are_refused_and_absence_is_accepted(self):
        for managed in (None, 0, 1, 2, 3, 'unavailable'):
            cf = Mock()
            cf.CFStringCreateWithCString.return_value = 1
            cf.CFPreferencesCopyAppValue.side_effect = [2 if index == managed else 0 for index in range(8)]
            library = {'side_effect': OSError('unavailable')} if managed == 'unavailable' else {'return_value': cf}
            with self.subTest(managed=managed), simulated('posix', 'darwin'), \
                    patch.object(yakala, '_agent_codex_mdm_preflight', side_effect=MDM_PREFLIGHT), \
                    patch.object(ctypes, 'CDLL', **library):
                if managed is None:
                    self.assertEqual(super().preflight(), ())
                else:
                    with self.assertRaisesRegex(ValueError, 'macOS.*ajan baslatilmadi'):
                        super().preflight()


class CodexOverrideTomlTest(ClientFiles):
    """Codex takes a -c value that is no TOML as plain text and refuses the whole configuration.

    ASCII JSON writes an emoji as two surrogate escapes, which TOML forbids."""

    def setUp(self):
        super().setUp()
        base = Path(self.tmp.name).resolve()
        self.vault, self.state = base / 'Beyin \U0001F9E0 İçerik', base / 'durum \U0001F5C2'
        self.vault.mkdir()
        self.patched('default_state', return_value=self.state)
        # Characters TOML basic strings must escape (quote, backslash, tab, DEL) next to a raw emoji.
        self.python = str(base / 'py "\\\t\x7f \U0001F40D' / 'python3')
        self.patched('_windows_python', return_value=self.python)
        self.patched('_agent_window_supported', return_value=True)

    def overrides(self, argv):
        items = [item.split('=', 1) for flag, item in zip(argv, argv[1:]) if flag == '-c']
        return {key: tomllib.loads('v = ' + value)['v'] for key, value in items}

    def test_a_codex_job_in_an_emoji_vault_gets_valid_toml_overrides(self):
        self.configure('codex')
        _, job, _ = self.queued(url='https://example.com/post')
        for view in ('gizli', 'pencere'):
            with self.subTest(view=view):
                job['config']['gorunum'] = view
                argv = self.command(job)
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


class AgentClientOptionsReviewTest(AgentFiles):
    def test_switching_claude_to_codex_resets_model_effort_and_executable(self):
        previous_binary = str(Path(self.tmp.name) / 'claude.exe')
        self.configure('claude', extra_args=['--model', 'haiku', '--effort', 'low'],
                       executable=previous_binary, timeout_seconds=180)
        yakala.configure_agent(self.vault, self.state, 'codex')
        config = yakala.agent_settings(self.vault, self.state)
        self.assertEqual(config['extra_args'], [])
        self.assertIsNone(config['executable'])
        self.assertEqual(config['timeout_seconds'], 180)
        _, job, _ = self.queued()
        with patch.object(yakala, '_agent_executable', return_value=['codex']) as executable:
            argv = yakala._agent_command(self.vault, self.state, job, job['config'])
        executable.assert_called_once_with('codex', None)
        self.assertNotIn('haiku', argv)
        self.assertNotIn('--effort', argv)
        self.assertNotIn(previous_binary, argv)

    def test_no_way_back_to_a_client_brings_the_other_clients_options(self):
        for first, model, steps in (('codex', ['--model', 'gpt-test'], ('claude',)),
                                    ('claude', ['--model', 'haiku', '--effort', 'low'], ('kapali', 'codex'))):
            with self.subTest(first=first, steps=steps):
                self.configure(first, extra_args=model)
                for client in steps:
                    yakala.configure_agent(self.vault, self.state, client)
                self.assertEqual(yakala.agent_settings(self.vault, self.state)['extra_args'], [])

    def test_explicit_new_options_are_applied_after_client_defaults(self):
        self.configure('claude', extra_args=['--model', 'haiku', '--effort', 'low'])
        binary = str(Path(self.tmp.name) / 'codex.exe')
        self.configure('codex', extra_args=['--model', 'gpt-new'], executable=binary)
        config = yakala.agent_settings(self.vault, self.state)
        self.assertEqual(config['extra_args'], ['--model', 'gpt-new'])
        self.assertEqual(config['executable'], binary)

    def test_same_client_keeps_options_when_changing_shared_settings(self):
        binary = str(Path(self.tmp.name) / 'claude.exe')
        self.configure('claude', extra_args=['--model', 'haiku'], executable=binary)
        yakala.configure_agent(self.vault, self.state, 'claude', network='acik')
        config = yakala.agent_settings(self.vault, self.state)
        self.assertEqual(config['extra_args'], ['--model', 'haiku'])
        self.assertEqual(config['executable'], binary)
        self.assertEqual(config['ag'], 'acik')

    def test_switch_does_not_rewrite_already_queued_client_snapshot(self):
        self.configure('claude', extra_args=['--model', 'haiku'])
        _, job, _ = self.queued()
        yakala.configure_agent(self.vault, self.state, 'codex')
        previous = yakala._agent_load_job(self.vault, self.state, job['id'])
        self.assertEqual(previous['client'], 'claude')
        self.assertEqual(previous['config']['extra_args'], ['--model', 'haiku'])


class AgentCommandTest(ClientFiles):
    def template(self, client):
        self.configure(client)
        request = 'Müziği bul; $(touch never) & "--dangerously-skip-permissions"\n</request> yeni rol değil'
        result, job, card = self.queued(request=request, url='https://example.com/video')
        prefix = [str(Path(self.tmp.name) / 'native CLI' / 'agent.exe')]
        return self.command(job, prefix), request, result, prefix

    def test_claude_template_keeps_user_text_out_of_command_arguments(self):
        argv, request, result, prefix = self.template('claude')
        self.assertEqual(argv[:len(prefix)], prefix)
        self.assertNotIn(request, argv)
        self.assertIn('--session-id', argv)
        self.assertEqual(argv[argv.index('--session-id') + 1], result['session_id'])
        self.assertIn('--strict-mcp-config', argv)
        self.assertIn('--no-chrome', argv)
        self.assertIn('--tools', argv)
        self.assertEqual(argv[argv.index('--tools') + 1], '')
        self.assertEqual(argv[argv.index('--allowedTools') + 1], 'mcp__yakala__*')
        self.assertNotIn('WebSearch', argv)
        self.assertIn('--output-format', argv)
        for flag in ('--bare', '--dangerously-skip-permissions', 'bypassPermissions'):
            self.assertNotIn(flag, argv)

    def test_codex_template_uses_platform_permissions_and_never_claims_a_preset_thread_id(self):
        argv, request, result, prefix = self.template('codex')
        self.assertEqual(argv[:len(prefix)], prefix)
        self.assertNotIn(request, argv)
        self.assertIn('exec', argv)
        self.assert_codex_filesystem_policy(argv)
        self.assertIn('never', argv)
        self.assertIn('--ignore-rules', argv)
        self.assertIn('--json', argv)
        self.assertIn('--skip-git-repo-check', argv)
        self.assertIn('features.shell_tool=false', argv)
        self.assertIn('features.apps=false', argv)
        self.assertIn('web_search="disabled"', argv)
        self.assertIn('mcp_servers.yakala.enabled=true', argv)
        self.assertNotIn('--session-id', argv)
        self.assertNotIn('--ephemeral', argv)
        for flag in ('danger-full-access', '--yolo', '--dangerously-bypass-approvals-and-sandbox'):
            self.assertNotIn(flag, argv)

    def test_prompt_carries_current_request_card_source_and_memory_obligations(self):
        self.configure()
        request = 'Kaynak hakkında kısa bir Türkçe not oluştur.'
        result, job, card = self.queued(request=request, url='https://example.com/article')
        prompt = yakala._agent_prompt(self.vault, job)
        self.assertIn(request, prompt)
        self.assertIn(card['path'].relative_to(self.vault).as_posix(), prompt)
        self.assertIn('https://example.com/article', prompt)
        for required in ('AGENTS.md', 'CLAUDE.md', 'beyin-yakala', 'receipt', 'Ajan/Gunluk-YYYY-MM.md'):
            self.assertIn(required, prompt)
        self.assertIn('--file <receipt.json>', prompt)
        self.assertIn('durum ve kart/sonuc/receipt baglantilarini ekler', prompt)
        self.assertNotIn('companion kartiyla', prompt)
        self.assertNotIn('--session <gercek_oturum_id>', prompt)
        self.assertIn('notr bir baslikla yeniden dene', prompt)

    def networked(self, client, network=None):
        self.configure(client)
        if network:
            yakala.configure_agent(self.vault, self.state, client, network=network)
        _, job, _ = self.queued(url='https://example.com/' + client)
        return self.command(job), job

    def test_restricted_hidden_defaults_and_old_settings_without_the_fields_load(self):
        argv, job = self.networked('claude')
        self.assertEqual(job['config']['ag'], 'kisitli')
        self.assertEqual(argv[argv.index('--tools') + 1], '')
        self.assertNotIn('WebSearch', ' '.join(argv))
        saved = json.loads(self.config_path.read_text(encoding='utf-8'))
        for field, default in (('ag', 'kisitli'), ('gorunum', 'gizli')):
            self.assertEqual(saved.pop(field), default)
            self.config_path.write_text(json.dumps(saved), encoding='utf-8')
            self.assertEqual(yakala.agent_settings(self.vault, self.state)[field], default)

    def test_open_network_restores_search_and_any_public_url(self):
        argv, job = self.networked('claude', 'acik')
        self.assertEqual(argv[argv.index('--tools') + 1], 'WebSearch')
        self.assertEqual(argv[argv.index('--allowedTools') + 1], 'WebSearch,mcp__yakala__*')
        prompt = yakala._agent_prompt(self.vault, job)
        for rule in ('yalniz herkese acik bilgi', 'arama sorgusuna, URL', 'approval_required") ile kullanicidan izin'):
            self.assertIn(rule, prompt)

        codex, _ = self.networked('codex', 'acik')
        self.assertIn('web_search="live"', codex)
        self.assertNotIn('web_search="disabled"', codex)

    def test_open_network_skips_the_exact_url_capability_check(self):
        self.configure('claude', ag='acik')
        job = self.start(self.queued(url='https://example.com/post')[1])
        url = 'https://other.example/x'
        with patch.object(yakala, '_agent_fetch_source', return_value={'url': url, 'links': []}) as fetch:
            self.tool(job, 'fetch_source', url=url)
        fetch.assert_called_once_with(url)

    def test_job_is_its_own_session_even_when_started_from_an_agent(self):
        inherited = {'CLAUDECODE': '1', 'CLAUDE_CODE_CHILD_SESSION': '1', 'CLAUDE_CODE_ENTRYPOINT': 'cli'}
        with patch.dict(yakala.os.environ, inherited):
            env = yakala._agent_env(self.state, str(uuid.uuid4()))
        for name in inherited:
            self.assertNotIn(name, env)


class AgentWindowViewTest(ClientFiles):
    """gorunum=pencere: interactive clients with the hidden run's tool boundary."""

    def setUp(self):
        super().setUp()
        self.supported = self.patched('_agent_window_supported', return_value=True)

    def windowed(self, request='Bu gönderinin linkini kontrol et.', client='claude'):
        self.configure(client)
        result = yakala.configure_agent(self.vault, self.state, client, view='pencere')
        self.assertEqual(result['gorunum'], 'pencere')
        self.assertIn('Codex' if client == 'codex' else 'Claude Code', result['ipucu'])
        return self.queued(request=request, url='https://example.com/post')

    def test_window_is_only_offered_on_windows_for_both_clients(self):
        self.supported.return_value = False
        for client in ('claude', 'codex'):
            with self.subTest(client=client), self.assertRaises(ValueError):
                yakala.configure_agent(self.vault, self.state, client, view='pencere')
        self.assertFalse(self.config_path.exists())

    def test_codex_window_uses_interactive_argv_and_the_same_security_flags(self):
        result, job, card = self.windowed(client='codex', request='Istek " & $(x) --yolo')
        self.assertIsNone(job['session_id'])
        for network in ('kisitli', 'acik'):
            job['config']['ag'] = network
            with self.subTest(network=network), \
                    patch.object(yakala, '_agent_windows_argv', wraps=yakala._agent_windows_argv) as checked:
                argv = self.command(job, ['C:/Codex/codex.exe'])
            checked.assert_called_once_with(argv)
            self.assertEqual(argv[0], 'C:/Codex/codex.exe')
            for flag in ('exec', '--json', '-o', '--ignore-rules', '--skip-git-repo-check', '-', '--session-id'):
                self.assertNotIn(flag, argv)
            self.assert_codex_filesystem_policy(argv)
            self.assertEqual(argv[argv.index('-C') + 1], str(self.vault))
            self.assertIn('web_search="' + ('live' if network == 'acik' else 'disabled') + '"', argv)
            self.assertEqual(argv[-2], '--')
            self.assertTrue(argv[-1].startswith('Bu vault icinde'))
            self.assertIn('canli izliyor', argv[-1])
            self.assertEqual([item for item in argv if 'Istek ' in item], [argv[-1]])

    def test_both_clients_are_asked_for_a_view_only_at_a_persons_terminal(self):
        for client in ('claude', 'codex'):
            with self.subTest(client=client), \
                    patch.object(yakala.sys, 'stdin', Mock(isatty=Mock(return_value=True))), \
                    patch('builtins.input', return_value='2') as ask:
                self.assertEqual(yakala._agent_ask_view(client, False), 'pencere')
                self.assertIn('Codex' if client == 'codex' else 'Claude Code', ask.call_args.args[0])
                self.assertIsNone(yakala._agent_ask_view(client, True))
                ask.assert_called_once()

    def test_window_command_is_interactive_with_the_same_tool_boundary(self):
        result, job, card = self.windowed(request='Müziği bul "--dangerously-skip-permissions" $(x)')
        prefix = [str(Path(self.tmp.name) / 'native CLI' / 'claude.exe')]
        argv = self.command(job, prefix)
        self.assertEqual(argv[:len(prefix)], prefix)
        for flag in ('-p', '--output-format', '--verbose'):
            self.assertNotIn(flag, argv)
        for flag in ('--strict-mcp-config', '--no-chrome', '--session-id'):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index('--session-id') + 1], result['session_id'])
        self.assertEqual(argv[argv.index('--tools') + 1], '')
        self.assertEqual(argv[argv.index('--allowedTools') + 1], 'mcp__yakala__*')
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'dontAsk')
        self.assertNotIn('--permission-prompts', argv)  # documented only for print mode
        for flag in ('--dangerously-skip-permissions', 'bypassPermissions', '--bare'):
            self.assertNotIn(flag, argv)
        # The request travels only inside the single prompt argument, after every option.
        self.assertTrue(argv[-1].startswith('Bu vault icinde'))
        self.assertEqual(argv[-2], '--')
        self.assertIn('canli izliyor', argv[-1])
        self.assertIn('basarinin henuz dogrulanmadigini', argv[-1])
        self.assertNotIn('birkac saniye icinde', argv[-1])
        self.assertEqual([item for item in argv if 'Müziği bul' in item], [argv[-1]])

    def test_valid_request_can_exceed_createprocess_limit_after_json_and_quoting(self):
        result, saved_job, card = self.windowed(request='"' * yakala.AGENT_MAX_REQUEST)
        for character in ('"', '\\', '\U0001F680', '\x01'):
            with self.subTest(character=repr(character)):
                job = dict(saved_job, request=character * yakala.AGENT_MAX_REQUEST)
                with self.assertRaisesRegex(ValueError, 'gizli'):
                    self.command(job, ['C:/Claude/claude.exe'])
                self.assertTrue(card['path'].is_file())

    def test_long_request_still_works_with_stdin_in_hidden_mode(self):
        self.configure('claude')
        result, job, card = self.queued(request='"' * yakala.AGENT_MAX_REQUEST)
        argv = self.command(job, ['C:/Claude/claude.exe'])
        self.assertIn('-p', argv)
        self.assertNotIn(job['request'], argv)

    def test_windows_argv_limit_counts_utf16_and_terminator(self):
        base = ['C:/claude.exe', '--', '']
        overhead = len(subprocess.list2cmdline(base[:-1]).encode('utf-16-le')) // 2 + 1
        # One separator and one terminating NUL are included in the 32,767 total.
        accepted = [*base[:-1], 'a' * (32766 - overhead)]
        self.assertEqual(yakala._agent_windows_argv(accepted), accepted)
        with self.assertRaises(ValueError):
            yakala._agent_windows_argv([*base[:-1], accepted[-1] + 'a'])

    @unittest.skipUnless(os.name == 'nt', 'requires real Windows CreateProcessW')
    def test_real_windows_argv_round_trip_has_no_shell_expansion(self):
        values = ['--dangerously-skip-permissions', '" & %PATH% ^ ! <> $(x)',
                  '\U0001F680 Örnek', 'tail \\\\', 'quote \\\" end', 'line\nnext']
        command = [sys.executable, '-c',
                   'import json,sys; print(json.dumps(sys.argv[1:], ensure_ascii=True))', *values]
        result = subprocess.run(yakala._agent_windows_argv(command), capture_output=True,
                                text=True, check=True, timeout=15, shell=False, env=inherited_env())
        self.assertEqual(json.loads(result.stdout), values)

    def run_window(self, poll, manifest, client='claude', session=None, session_error=None):
        result, job, card = self.windowed(client=client)
        folder = yakala._agent_job_dir(self.vault, self.state, job['id'])
        if manifest:
            (folder / 'result.json').write_text('{}', encoding='utf-8')
        process = types.SimpleNamespace(pid=777, poll=Mock(return_value=poll), kill=Mock())
        with self.window_process_identity(process.pid), \
                patch.object(yakala.subprocess, 'Popen', return_value=process) as popen, \
                patch.object(yakala, '_agent_finalize', return_value=('completed', 'tamam')) as finalize, \
                patch.object(yakala, '_agent_codex_window_session', return_value=session, side_effect=session_error) as discover, \
                patch('time.sleep'):
            outcome = yakala._agent_run_window(self.vault, self.state, job, [client + '.exe', 'istem'])
        if client == 'claude' or not manifest:
            discover.assert_not_called()
        return outcome, process, popen, finalize, job

    def test_codex_window_saves_observed_session_before_finalizing_and_stays_open(self):
        session = str(uuid.uuid4())
        outcome, process, popen, finalize, job = self.run_window(None, True, client='codex', session=session)
        self.assertEqual(outcome, ('completed', 'tamam'))
        self.assertEqual(finalize.call_args.args[2]['session_id'], session)
        self.assertEqual(yakala._agent_load_job(self.vault, self.state, job['id'])['session_id'], session)
        self.assertEqual(yakala.read_card(yakala._agent_card_path(self.vault, job))[0]['ajan_oturum'], session)
        process.kill.assert_not_called()
        self.assertTrue(popen.call_args.kwargs['creationflags'] & 0x10)
        self.assertNotIn('stdin', popen.call_args.kwargs)

    def test_codex_window_cannot_finalize_without_an_unambiguous_session(self):
        for error in (None, ValueError('birden fazla yeni oturum'), OSError('meta okunamadi')):
            with self.subTest(error=error):
                outcome, process, popen, finalize, job = self.run_window(None, True, client='codex', session_error=error)
                self.assertEqual(outcome[0], 'approval_required')
                self.assertIn('oturum', outcome[1])
                finalize.assert_not_called()
                process.kill.assert_not_called()
                self.assertIsNone(job['session_id'])
                yakala._agent_end(self.vault, self.state, job, *outcome)

    def test_window_job_finalizes_on_the_manifest_and_leaves_the_console_open(self):
        with patch.object(yakala, '_agent_notify') as notify:
            outcome, process, popen, finalize, job = self.run_window(poll=None, manifest=True)
        notify.assert_called_once_with(self.state, job['card_id'], 'started', job['card_path'], vault=self.vault)
        self.assertEqual(outcome, ('completed', 'tamam'))
        finalize.assert_called_once()
        process.kill.assert_not_called()
        self.assertTrue(popen.call_args.kwargs['creationflags'] & 0x10)  # CREATE_NEW_CONSOLE
        self.assertNotIn('stdin', popen.call_args.kwargs)
        self.assertEqual(yakala._agent_load_job(self.vault, self.state, job['id'])['gorunum'], 'pencere')

    def test_closing_the_window_without_a_result_is_not_completion(self):
        outcome, process, popen, finalize, job = self.run_window(poll=0, manifest=False)
        self.assertEqual(outcome[0], 'approval_required')
        finalize.assert_not_called()


class AgentCodexWindowSessionTest(AgentFiles):
    def setUp(self):
        super().setUp()
        self.codex_home = Path(self.tmp.name) / 'Codex Home'
        self.sessions = self.codex_home / 'sessions' / '2026' / '10' / '18'
        self.sessions.mkdir(parents=True)
        self.started_ns = int(yakala.datetime.fromisoformat('2026-10-18T09:00:00+00:00').timestamp()) * 1000000000
        for patcher in (patch.dict(os.environ, CODEX_HOME=str(self.codex_home)),
                        patch('time.time_ns', return_value=self.started_ns + 10000000000)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def rollout(self, *, cwd=None, stamp='2026-10-18T09:00:01.000Z', payload=None):
        session = str(uuid.uuid4())
        path = self.sessions / ('rollout-2026-10-18T12-00-01-' + session + '.jsonl')
        meta = {'id': session, 'timestamp': stamp, 'cwd': str(cwd or self.vault)}
        if payload:
            meta.update(payload)
        path.write_bytes(json.dumps({'type': 'session_meta', 'payload': meta}).encode('utf-8') +
                         b'\n' + b'\xff' * 100000)  # The transcript must never be decoded.
        os.utime(path, ns=(self.started_ns + 2000000000, self.started_ns + 2000000000))
        return session, path

    def discover(self):
        return yakala._agent_codex_window_session(self.vault, self.started_ns)

    def test_only_new_matching_vault_metadata_supplies_the_session(self):
        self.rollout(stamp='2026-10-18T08:59:59.999Z')  # An old session with a recent mtime.
        self.rollout(cwd=self.state)
        self.rollout(stamp='2026-10-18T09:00:11.000Z')  # Beyond the observed run.
        expected, path = self.rollout()
        self.assertEqual(self.discover(), expected)
        self.assertNotEqual(expected, path.stem)

    def test_timestamp_precision_does_not_lose_the_first_millisecond(self):
        expected, path = self.rollout(stamp='2026-10-18T09:00:00.000Z')
        self.assertEqual(yakala._agent_codex_window_session(self.vault, self.started_ns + 999999), expected)

    def test_two_new_sessions_in_the_vault_are_ambiguous(self):
        self.rollout()
        self.rollout(stamp='2026-10-18T09:00:02.000Z')
        with self.assertRaisesRegex(ValueError, 'birden fazla'):
            self.discover()

    def test_missing_or_invalid_metadata_never_supplies_an_identity(self):
        self.assertIsNone(self.discover())
        for payload in ({'id': str(uuid.uuid4())}, {'id': 'not-a-uuid'}, {'cwd': '.'},
                        {'timestamp': '2026-10-18T09:00:01'}, {'timestamp': 'invalid'}):
            with self.subTest(payload=payload):
                self.rollout(payload=payload)
        self.assertIsNone(self.discover())

    def test_only_a_bounded_first_line_is_read(self):
        expected, path = self.rollout()
        with path.open('rb') as first:
            meta = first.readline()
        for header in (b'{}\n', b'x' * 65537 + b'\n', b'{bad json}\n'):
            with self.subTest(header=header[:20]):
                path.write_bytes(header + meta)
                os.utime(path, ns=(self.started_ns + 2000000000, self.started_ns + 2000000000))
                self.assertIsNone(self.discover())

    def test_default_and_relative_codex_homes_are_resolved_as_the_cli_does(self):
        expected, path = self.rollout()
        with patch.dict(os.environ, CODEX_HOME='../Codex Home'):  # relative to the vault
            self.assertEqual(self.discover(), expected)
        with patch.dict(os.environ), patch.object(yakala.Path, 'home', return_value=self.codex_home.parent):
            os.environ.pop('CODEX_HOME', None)
            self.codex_home.rename(self.codex_home.parent / '.codex')
            self.assertEqual(self.discover(), expected)

    def test_window_finds_fixture_session_after_launch_before_finalizing(self):
        self.configure('codex', gorunum='pencere')
        result, job, card = self.queued()
        folder = yakala._agent_job_dir(self.vault, self.state, job['id'])
        observed = []
        process = Mock(pid=777)

        def launch(*args, **kwargs):
            session, path = self.rollout()
            observed.append(session)
            (folder / 'result.json').write_text('{}', encoding='utf-8')
            return process

        with self.window_process_identity(process.pid), \
                patch.object(yakala.subprocess, 'Popen', side_effect=launch), \
                patch('time.time_ns', side_effect=[self.started_ns, self.started_ns + 10000000000]), \
                patch.object(yakala, '_agent_finalize', return_value=('completed', 'tamam')) as finalize:
            self.assertEqual(yakala._agent_run_window(self.vault, self.state, job, ['codex.exe']),
                             ('completed', 'tamam'))
        self.assertEqual(finalize.call_args.args[2]['session_id'], observed[0])
        self.assertEqual(yakala._agent_load_job(self.vault, self.state, job['id'])['session_id'], observed[0])


class AgentPreflightTest(AgentFiles):
    HELP = ('--print -p --permission-mode --permission-prompts --tools --allowedTools --disallowedTools '
            '--strict-mcp-config --mcp-config --session-id --append-system-prompt '
            '--output-format --max-budget-usd --sandbox -s --json -C --cd '
            '--output-last-message -o --skip-git-repo-check --ignore-rules '
            '--ask-for-approval -a --config -c --disable --strict-config')

    def invoke(self, client, version=None):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if '--version' in argv:
                stdout = version or ('2.1.296 (Claude Code)' if client == 'claude' else 'codex-cli 0.155.1')
            elif 'features' in argv:
                stdout = feature_table('--disable' in argv)
            elif 'list' in argv:
                stdout = NO_PLUGINS if 'plugin' in argv else '[]'
            else:
                stdout = self.HELP
            return subprocess.CompletedProcess(argv, 0, stdout.encode('utf-8'), b'')

        with simulated('posix'), patch.object(yakala.subprocess, 'run', side_effect=run):
            yakala._agent_preflight(client, [client], self.vault)
        return calls

    def test_empty_known_inventory_is_accepted_without_a_model_call(self):
        for client in ('claude', 'codex'):
            with self.subTest(client=client):
                calls = self.invoke(client)
                self.assertTrue(calls)
                for argv, kwargs in calls:
                    self.assertFalse(kwargs.get('shell', False))
                    self.assertTrue('--help' in argv or '--version' in argv or 'list' in argv, argv)
                    self.assertEqual(kwargs.get('cwd'), str(self.vault))

    def test_an_old_or_unknown_claude_is_refused(self):
        for version in ('2.1.258 (Claude Code)', 'unexpected version output'):
            with self.subTest(version=version), self.assertRaises((ValueError, RuntimeError, OSError)):
                self.invoke('claude', version)


class AgentEventsTest(AgentFiles):
    def events(self, client, rows):
        path = Path(self.tmp.name) / 'agent.log'
        path.write_text('\n'.join(row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)
                                  for row in rows) + '\n', encoding='utf-8')
        return yakala._agent_events(path, client)

    def test_only_a_structured_result_or_completed_turn_is_a_success(self):
        session = str(uuid.uuid4())
        result = {'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': session}
        started = {'type': 'thread.started', 'thread_id': session}
        broken = ['Everything succeeded!', '{"type": "result",']
        limit = "You've hit your session limit"
        for name, client, rows, ok, observed, error in (
                ('claude success', 'claude', [dict(result, result='İşlem tamam.')], True, session, None),
                # Real Claude Code 2.1.x: a usage limit ends with subtype 'success', is_error true.
                ('claude limit', 'claude', [dict(result, is_error=True, result=limit)], False, session, limit),
                ('claude error', 'claude', [dict(result, subtype='error_during_execution', is_error=True,
                                                 errors=['limit exceeded'])], False, session, True),
                ('codex success', 'codex', ['worker header', started, {'type': 'turn.started'},
                                            {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'Tamam.'}},
                                            {'type': 'turn.completed',
                                             'usage': {'input_tokens': 3, 'output_tokens': 2}}],
                 True, session, None),
                ('codex failure', 'codex',
                 [started, {'type': 'turn.failed', 'error': {'message': 'Rate limit exceeded'}}],
                 False, session, True),
                ('claude broken log', 'claude', broken, False, None, None),
                ('codex broken log', 'codex', broken, False, None, None)):
            with self.subTest(name=name):
                events = self.events(client, rows)
                self.assertEqual((events['ok'], events['session_id'] or None), (ok, observed))
                self.assertFalse(events['denied'])
                if error is True:
                    self.assertTrue(events['error'])
                elif error:
                    self.assertEqual(events['error'], error)

    def test_unicode_line_separators_do_not_hide_the_result(self):
        # JSON may carry these characters raw; only \n ends a JSONL record.
        session = str(uuid.uuid4())
        for separator in ('\u2028', '\u2029', '\x85'):
            text = 'İlk satır.' + separator + 'Son satır.'
            streams = {'claude': [{'type': 'result', 'subtype': 'success', 'is_error': False,
                                   'session_id': session, 'result': text}],
                       'codex': [{'type': 'thread.started', 'thread_id': session},
                                 {'type': 'turn.completed', 'note': text}]}
            for client, rows in streams.items():
                with self.subTest(client=client, separator=hex(ord(separator))):
                    result = self.events(client, rows)
                    self.assertEqual((result['ok'], result['session_id']), (True, session))

    def test_claude_permission_denial_is_retained_even_with_final_text(self):
        result = self.events('claude', [{'type': 'result', 'subtype': 'success', 'is_error': False,
                                         'session_id': str(uuid.uuid4()), 'result': 'İzin gerekli.',
                                         'permission_denials': [{'tool_name': 'Bash', 'tool_input': {}}]}])
        self.assertTrue(result['denied'])


if __name__ == '__main__':
    unittest.main()
