#!/usr/bin/env python3
"""Default-off locks for the optional advisor: no config, no import, no network, no text."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, install, isolated_env, run_python

CLI = ROOT / 'scripts/beyin_v3.py'
ENTRY = ROOT / 'scripts/beyin_entry.py'
SCRIPTS = ROOT / 'template/.claude/scripts'
HOOK = SCRIPTS / 'beyin_v3_hook.py'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_jev_client as client
import beyin_v3_laya as laya

# Distinctive markers: a leak into a file or a status payload is unmistakable.
KEY = 'MARKERFAKEKEYNEVERREAL'
QUERY = 'MARKERQUERYTEXT'
STATEMENT = 'MARKERSTATEMENTTEXT'

# A wrapper takes its paths from argv, runs the real entry point with any network refused,
# then reports which modules the run imported. NetworkAttempted derives from BaseException
# so a hook or CLI "except Exception" cannot swallow an attempted call.
PREAMBLE = '''import contextlib, importlib.util, io, json, socket, sys, urllib.request


class NetworkAttempted(BaseException):
    pass


def refuse(*args, **kwargs):
    raise NetworkAttempted('network attempted')


socket.socket.connect = refuse
urllib.request.OpenerDirector.open = refuse


def report(payload):
    payload['modules'] = sorted(name for name in sys.modules if 'jev' in name or 'laya' in name)
    sys.stdout.write('REPORT:' + json.dumps(payload))
'''

HOOK_WRAPPER = PREAMBLE + '''
scripts, hook, vault, state = sys.argv[1:5]
sys.path.insert(0, scripts)
spec = importlib.util.spec_from_file_location('hook_under_test', hook)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
for event in ('UserPromptSubmit', 'SessionStart'):
    sys.argv = ['hook', '--vault', vault, '--state', state, '--harness', 'claude']
    sys.stdin = io.StringIO(json.dumps({'hook_event_name': event, 'prompt': 'kisa notlar',
                                        'session_id': 'sentetik-oturum'}))
    with contextlib.redirect_stdout(io.StringIO()):
        module.main()
report({})
'''

DOCTOR_WRAPPER = PREAMBLE + '''
cli, vault, state = sys.argv[1:4]
spec = importlib.util.spec_from_file_location('cli_under_test', cli)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    code = module.main(['--vault', vault, '--state', state, 'doctor'])
report({'code': code, 'result': json.loads(buffer.getvalue())})
'''


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class JevToggleTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-jev-toggle-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        self.calls = []

    def cli(self, *arguments, env=None):
        return run_python(CLI, ['--vault', self.vault, '--state', self.state, *arguments],
                          ROOT, env or self.env)

    def jev(self, *arguments):
        result = self.cli('jev', *arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def wrapper(self, name, body, arguments):
        path = self.root / name
        path.write_text(body, encoding='utf-8')
        result = run_python(path, arguments, ROOT, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        text = result.stdout.decode('utf-8', errors='replace')
        self.assertIn('REPORT:', text, text)
        return json.loads(text.split('REPORT:', 1)[1])

    def card(self):
        return dict(id='one', title='Sentetik', statement=STATEMENT, scope='user', domains=['demo'])

    def transport(self, endpoint, body, key, timeout):
        self.calls.append(body)
        return dict(answers={name: dict(type='score', score=1.5) for name in body['questions']},
                    usage=dict(input_tokens=7, output_tokens=2))

    def forbidden(self, *arguments):
        raise AssertionError('transport must not be called')


class FreshInstallTest(JevToggleTestCase):
    def test_install_leaves_no_advisor_state_and_no_key_anywhere(self):
        env = dict(self.env, TYPESAFE_API_KEY=KEY, TYPESAFE_BASE_URL='https://marker.invalid')
        installed = install(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        for name in ('jev.json', 'jev.disabled', 'jev-calls.jsonl'):
            self.assertFalse((self.state / name).exists(), name)
        for root in (self.vault, self.state):
            for path in root.rglob('*'):
                if path.is_file() and not path.is_symlink():
                    self.assertNotIn(KEY.encode(), path.read_bytes(), str(path))


class NoConfigImportTest(JevToggleTestCase):
    def test_doctor_when_parser_inspects_choices(self):
        # Exercise eager choices inspection even on older argparse versions.
        wrapper = DOCTOR_WRAPPER.replace("buffer = io.StringIO()", """
import argparse
original = argparse.ArgumentParser.add_argument
def inspect_choices(self, *args, **kwargs):
    if kwargs.get('choices') is not None:
        tuple(kwargs['choices'])
    return original(self, *args, **kwargs)
argparse.ArgumentParser.add_argument = inspect_choices
buffer = io.StringIO()
""")
        report = self.wrapper('choices_wrapper.py', wrapper, [CLI, self.vault, self.state])
        self.assertEqual(report['code'], 0)
        self.assertEqual(report['modules'], [])

    def test_hook_without_config_never_imports_the_client(self):
        report = self.wrapper('hook_wrapper.py', HOOK_WRAPPER, [SCRIPTS, HOOK, self.vault, self.state])
        self.assertEqual(report['modules'], [])
        self.assertFalse((self.state / 'jev.json').exists())

    def test_doctor_without_config_reports_off_without_importing_the_client(self):
        report = self.wrapper('doctor_wrapper.py', DOCTOR_WRAPPER, [CLI, self.vault, self.state])
        self.assertEqual(report['code'], 0)
        self.assertEqual(report['modules'], [])
        self.assertEqual(report['result']['jev'], {'mode': 'off', 'configured': False})
        self.assertIs(report['result']['automatic_model_calls'], False)

    def test_doctor_status_field_ignores_the_advisor(self):
        before = json.loads(self.cli('doctor').stdout)
        self.jev('on', '--enable', 'auto_context')
        after = json.loads(self.cli('doctor').stdout)
        self.assertEqual(after['status'], before['status'])
        self.assertEqual(after['jev']['mode'], 'on')
        self.assertIs(after['automatic_model_calls'], True)


class ModeCommandTest(JevToggleTestCase):
    def test_on_then_status_keeps_auto_context_off(self):
        changed = self.jev('on')
        self.assertTrue(changed['changed'])
        current = self.jev('status')
        self.assertEqual(current['mode'], 'on')
        self.assertEqual(current['saved_mode'], 'on')
        for name in ('context', 'review', 'answer'):
            self.assertIs(current['features'][name], True, name)
        self.assertIs(current['features']['auto_context'], False)
        self.assertIs(current['automatic_model_calls'], False)
        self.assertNotIn('notice', current)
        self.assertIn('TYPESAFE_API_KEY', current['warning'])

    def test_auto_context_is_announced_and_off_keeps_the_feature_list(self):
        enabled = self.jev('on', '--enable', 'auto_context')
        self.assertIs(enabled['features']['auto_context'], True)
        self.assertIs(enabled['automatic_model_calls'], True)
        self.assertIn('private notes are never sent', enabled['notice'].lower())
        self.assertNotIn('first 600', enabled['notice'].lower())
        self.assertIn('query-selected passage', enabled['notice'].lower())
        self.assertIn('any section', enabled['notice'].lower())
        entry = load_module('v3_jev_toggle_entry_notice', ENTRY)
        human_notice = '\n'.join(entry.jev_lines(enabled))
        self.assertNotIn('ilk 600', human_notice.lower())
        self.assertIn('sorguya gore', human_notice.lower())
        self.assertIn('herhangi bir bolumunden', human_notice.lower())
        disabled = self.jev('off')
        self.assertEqual(disabled['mode'], 'off')
        self.assertIs(disabled['features']['auto_context'], True)
        self.assertIs(disabled['automatic_model_calls'], False)
        self.assertNotIn('warning', disabled)

    def test_shadow_can_disable_one_feature(self):
        result = self.jev('shadow', '--disable', 'answer')
        self.assertEqual(result['mode'], 'shadow')
        self.assertIs(result['features']['answer'], False)
        self.assertIs(result['features']['context'], True)

    def test_status_rejects_feature_flags(self):
        result = self.cli('jev', 'status', '--enable', 'context')
        self.assertEqual(result.returncode, 1)
        self.assertIn('status', json.loads(result.stderr)['message'])

    def test_cli_feature_choices_mirror_the_client(self):
        cli = load_module('v3_jev_toggle_cli', CLI)
        self.assertEqual(cli.JEV_FEATURES, client.FEATURES)
        self.assertEqual(cli.JEV_PROVIDERS, client.PROVIDERS)
        self.assertEqual(cli.LAYA_MODELS, laya.CHECKPOINTS)


class LayaCommandTest(JevToggleTestCase):
    def closed(self):
        import socket
        probe = socket.socket()
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
        probe.close()
        return 'http://127.0.0.1:%d' % port

    def test_laya_needs_no_typesafe_key_and_names_the_local_server(self):
        result = self.jev('shadow', '--provider', 'laya')
        self.assertEqual((result['provider'], result['mode'], result['shadow_only']), ('laya', 'shadow', True))
        self.assertNotIn('warning', result)
        self.assertIn('http://127.0.0.1:8765', result['provider_notice'])
        self.assertIn('LAYA_HOST=127.0.0.1', result['provider_notice'])
        self.assertIn('shadow-only', result['provider_notice'])
        enabled = self.jev('shadow', '--enable', 'auto_context')
        self.assertIn('local Laya server', enabled['notice'])
        self.assertIn('Private notes are never sent', enabled['notice'])
        self.assertIn('never change the context', enabled['notice'])
        self.assertNotIn('first 600', enabled['notice'].lower())
        self.assertIn('query-selected passage', enabled['notice'].lower())
        self.assertIn('any section', enabled['notice'].lower())
        entry = load_module('v3_jev_toggle_entry_laya_notice', ENTRY)
        human_notice = '\n'.join(entry.jev_lines(enabled))
        self.assertNotIn('ilk 600', human_notice.lower())
        self.assertIn('sorguya gore', human_notice.lower())
        self.assertIn('herhangi bir bolumunden', human_notice.lower())
        back = self.jev('on', '--provider', 'typesafe')
        self.assertIn('TYPESAFE_API_KEY', back['warning'])
        self.assertIn('laya', json.loads((self.state / 'jev.json').read_text(encoding='utf-8')))

    def test_option_errors_exit_one_without_writing(self):
        for arguments, message in ((('status', '--provider', 'laya'), 'status'), (('status', '--model', 'english'), 'status'),
                                   (('shadow', '--model', 'english'), 'laya_option_requires_laya_provider'),
                                   (('on', '--check'), '--check'),
                                   (('shadow', '--provider', 'laya', '--base-url', 'http://localhost:8765'), 'laya_option_invalid'),
                                   (('on', '--provider', 'laya'), 'laya_shadow_only')):
            with self.subTest(arguments=arguments):
                result = self.cli('jev', *arguments)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, json.loads(result.stderr)['message'])
                self.assertFalse((self.state / 'jev.json').exists())

    def test_on_with_laya_is_refused_with_a_code_and_an_ascii_turkish_hint(self):
        entry = load_module('v3_jev_toggle_entry_refusal', ENTRY)
        for arguments in (('on', '--provider', 'laya'), ('on', '--provider', 'laya', '--model', 'english', '--enable', 'auto_context')):
            with self.subTest(arguments=arguments):
                result = self.cli('jev', *arguments)
                self.assertEqual(result.returncode, 1)
                error = json.loads(result.stderr)
                self.assertEqual(error['message'], 'laya_shadow_only')
                self.assertIn('jev shadow --provider laya', error['hint'])
                self.assertIn('jev on --provider typesafe', error['hint'])
                self.assertEqual(error['hint'], error['hint'].encode('ascii', 'replace').decode('ascii'))
                self.assertFalse((self.state / 'jev.json').exists())
                human = entry.human_result(error, 'jev')
                self.assertTrue(human.startswith('Islem tamamlanamadi: laya_shadow_only\nLaya yalniz golge modda calisir'), human)
        self.jev('shadow', '--provider', 'laya')
        before = (self.state / 'jev.json').read_bytes()
        result = self.cli('jev', 'on')
        self.assertEqual((result.returncode, json.loads(result.stderr)['message']), (1, 'laya_shadow_only'))
        self.assertEqual((self.state / 'jev.json').read_bytes(), before)
        self.assertEqual(self.jev('on', '--provider', 'typesafe')['mode'], 'on')
        # Other errors carry no hint.
        self.assertNotIn('hint', json.loads(self.cli('jev', 'status', '--provider', 'laya').stderr))

    def test_check_probes_only_a_configured_laya(self):
        self.jev('shadow')
        self.assertEqual(self.jev('status', '--check')['server'], dict(checked=False, reason='not_applicable'))
        self.jev('shadow', '--provider', 'laya', '--base-url', self.closed(), '--model', 'english')
        status = self.jev('status', '--check')
        self.assertEqual(status['laya']['model'], 'english')
        self.assertIs(status['server']['checked'], True)
        self.assertIs(status['server']['reachable'], False)
        self.assertIs(status['server']['pinned_model_loaded'], False)
        self.assertNotIn('server', self.jev('status'))


class ConfigFileTest(JevToggleTestCase):
    def test_write_is_atomic_private_and_keeps_hand_added_keys(self):
        self.state.mkdir(parents=True)
        (self.state / 'jev.json').write_text('{"mode": "off", "timeout": 2}', encoding='utf-8')
        self.jev('on')
        path = self.state / 'jev.json'
        supplied = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(supplied['mode'], 'on')
        self.assertEqual(supplied['timeout'], 2)
        self.assertEqual(sorted(entry.name for entry in self.state.iterdir()), ['jev.json'])
        if os.name != 'nt':
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_broken_config_fails_the_command_and_is_left_untouched(self):
        self.state.mkdir(parents=True)
        path = self.state / 'jev.json'
        path.write_text('{bozuk', encoding='utf-8')
        result = self.cli('jev', 'on')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stderr)['message'], 'config_invalid')
        self.assertEqual(path.read_text(encoding='utf-8'), '{bozuk')


    def test_config_and_env_file_saved_with_a_utf8_bom_are_read(self):
        # Windows PowerShell 5.1 `Set-Content -Encoding utf8` starts a file with a BOM.
        self.state.mkdir(parents=True)
        env_file = self.root / 'anahtar.env'
        env_file.write_bytes(b'\xef\xbb\xbfTYPESAFE_API_KEY=uydurma-anahtar-000000\r\n')
        path = self.state / 'jev.json'
        path.write_bytes(b'\xef\xbb\xbf' + json.dumps(dict(mode='shadow', env_file=str(env_file))).encode('utf-8'))
        with patch.dict(os.environ, {}, clear=True):
            current = client.status(self.state)
            self.assertTrue(current['config_valid'])
            self.assertEqual(current['saved_mode'], 'shadow')
            self.assertTrue(current['key_present'])
            self.assertEqual(client.set_mode(self.state, 'off')['saved_mode'], 'off')
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['env_file'], str(env_file))


class KillSwitchTest(JevToggleTestCase):
    def test_env_and_file_stop_calls_without_changing_the_saved_mode(self):
        client.set_mode(self.state, 'on')
        switches = [('env', {'BEYIN_JEV_DISABLE': '1'}), ('file', {})]
        for name, environment in switches:
            with self.subTest(switch=name):
                if name == 'file':
                    (self.state / 'jev.disabled').write_text('', encoding='utf-8')
                with patch.dict(os.environ, environment, clear=True):
                    current = client.status(self.state)
                    advice = client.evaluate(self.state, QUERY, [self.card()], transport=self.forbidden)
                self.assertEqual(current['mode'], 'off')
                self.assertEqual(current['saved_mode'], 'on')
                self.assertIs(current['kill_switch'], True)
                self.assertEqual(advice['mode'], 'off')
        self.assertFalse(self.calls)

    def test_status_says_when_the_kill_switch_holds_only_in_this_process(self):
        # A hook started without BEYIN_JEV_DISABLE still calls; status must not read as the state's mode.
        entry = load_module('v3_jev_kill_scope_entry', ENTRY)
        client.set_mode(self.state, 'shadow', enable=['auto_context'])
        seen = {}
        for name, environment in (('env', dict(self.env, BEYIN_JEV_DISABLE='1')), ('file', self.env)):
            if name == 'file':
                (self.state / 'jev.disabled').write_text('', encoding='utf-8')
            result = self.cli('jev', 'status', env=environment)
            self.assertEqual(result.returncode, 0, result.stderr)
            current = json.loads(result.stdout)
            self.assertEqual((current['mode'], current['saved_mode'], current['kill_switch']), ('off', 'shadow', True))
            seen[name] = (current.get('kill_switch_source'), entry.human_result(current, 'jev'),
                          entry.human_result({'status': 'never_seen', 'jev': current}, 'doctor'))
        self.assertEqual((seen['env'][0], seen['file'][0]), ('env', 'file'))
        self.assertIn('Acil kapatma: acik (yalniz bu kabuk', seen['env'][1])
        self.assertIn('yalnız bu kabukta', seen['env'][2])
        self.assertNotIn('bu kabuk', seen['file'][1] + seen['file'][2])

    def test_one_status_reads_the_kill_switch_once(self):
        # jev.disabled can appear or go between two reads; one answer must not contradict itself.
        client.set_mode(self.state, 'shadow', enable=['auto_context'])
        real_exists, answers = Path.exists, iter([False, True] * 10)

        def flickering(path, *arguments, **keywords):
            return next(answers) if path.name == 'jev.disabled' else real_exists(path, *arguments, **keywords)
        with patch.dict(os.environ, {}, clear=True), patch.object(Path, 'exists', flickering):
            current = client.status(self.state)
        self.assertEqual(current['kill_switch'], current['kill_switch_source'] is not None)
        self.assertEqual(current['mode'] == 'off', current['kill_switch'])
        self.assertEqual(current['automatic_model_calls'], not current['kill_switch'])

    def test_env_kill_switch_text_names_only_the_inheriting_processes(self):
        # Whether another hook calls depends on its own environment and features: claim nothing about it.
        entry = load_module('v3_jev_kill_text_entry', ENTRY)
        client.set_mode(self.state, 'shadow')
        with patch.dict(os.environ, {'BEYIN_JEV_DISABLE': '1'}, clear=True):
            current = client.status(self.state)
        texts = (entry.human_result(current, 'jev'),
                 entry.human_result({'status': 'never_seen', 'jev': current}, 'doctor'))
        self.assertIn('yalniz onu tasiyan surecleri durdurur', texts[0])
        self.assertIn('yalnız onu taşıyan süreçleri durdurur', texts[1])
        for text in texts:
            self.assertNotIn('devam eder', text)

    def test_disabled_feature_returns_off_before_any_call(self):
        client.set_mode(self.state, 'on', disable=['answer'])
        item = dict(id='a', claim='Sentetik iddia.', quotes=[STATEMENT], context=[])
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': KEY}, clear=True):
            advice = client.evaluate(self.state, '', [item], purpose='answer_check', transport=self.forbidden)
        self.assertEqual(advice['mode'], 'off')
        self.assertIn('feature_disabled', advice['diagnostics'])
        self.assertFalse(self.calls)


class CallLogTest(JevToggleTestCase):
    def test_one_call_writes_one_counter_row_without_text_or_key(self):
        client.set_mode(self.state, 'on')
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': KEY}, clear=True):
            advice = client.evaluate(self.state, QUERY, [self.card()], transport=self.transport)
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(len(self.calls), 1)
        raw = (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8')
        rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['purpose'], 'retrieval')
        self.assertEqual(rows[0]['input_tokens'], 7)
        for marker in (QUERY, STATEMENT, KEY):
            self.assertNotIn(marker, raw)

    def test_oversized_log_shrinks_and_stays_valid_jsonl(self):
        self.state.mkdir(parents=True)
        path = self.state / 'jev-calls.jsonl'
        row = json.dumps(dict(purpose='retrieval', mode='on', at=round(time.time(), 3))) + '\n'
        path.write_text(row * (client.LOG_LIMIT // len(row) + 50), encoding='utf-8', newline='')
        before = path.stat().st_size
        self.assertGreater(before, client.LOG_LIMIT)
        client.log_event(self.state, dict(purpose='retrieval', mode='on'))
        self.assertLess(path.stat().st_size, before)
        lines = [line for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]
        self.assertTrue(lines)
        for line in lines:
            self.assertIsInstance(json.loads(line), dict)

    def test_oversized_log_with_invalid_utf8_rotates_without_raising(self):
        self.state.mkdir(parents=True)
        path = self.state / 'jev-calls.jsonl'
        row = (json.dumps(dict(purpose='retrieval', mode='on', at=round(time.time(), 3))) + '\n').encode('utf-8')
        corrupt = b'\xff\xfe\n'
        path.write_bytes(b'\xef\xbb\xbf' + corrupt + row * (client.LOG_LIMIT // len(row) + 50))
        before = path.stat().st_size
        self.assertGreater(before, client.LOG_LIMIT)
        client.log_event(self.state, dict(purpose='retrieval', mode='on'))
        self.assertLess(path.stat().st_size, before)
        self.assertGreater(client._recent(self.state)['calls'], 0)

    def test_recent_reads_log_with_bom_and_invalid_utf8_byte(self):
        self.state.mkdir(parents=True)
        path = self.state / 'jev-calls.jsonl'
        now = round(time.time(), 3)
        row1 = (json.dumps(dict(purpose='retrieval', mode='on', at=now, network_requests=1, latency_ms=100.0)) + '\n').encode('utf-8')
        row2 = (json.dumps(dict(purpose='auto_context', mode='on', at=now, cache_hit=True)) + '\n').encode('utf-8')
        path.write_bytes(b'\xef\xbb\xbf' + row1 + b'\xffbad-line\n' + row2)
        summary = client._recent(self.state)
        self.assertEqual(summary['calls'], 2)
        self.assertEqual(summary['network_requests'], 1)
        self.assertEqual(summary['cache_hits'], 1)


class StatusReportTest(JevToggleTestCase):
    def test_key_presence_is_reported_but_never_the_value(self):
        client.set_mode(self.state, 'shadow')
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': KEY}, clear=True):
            present = client.status(self.state)
        with patch.dict(os.environ, {}, clear=True):
            absent = client.status(self.state)
        self.assertIs(present['key_present'], True)
        self.assertIs(absent['key_present'], False)
        self.assertNotIn(KEY, json.dumps(present))

    def test_human_output_is_ascii_for_jev_and_plain_turkish_for_doctor(self):
        import io
        entry = load_module('v3_jev_toggle_entry', ENTRY)
        client.set_mode(self.state, 'on', enable=['auto_context'])
        with patch.dict(os.environ, {}, clear=True):
            current = dict(client.status(self.state), notice='auto_context', warning='key')
        rendered = [entry.human_result(current, 'jev'),
                    entry.human_result({'status': 'never_seen', 'jev': current}, 'doctor'),
                    entry.human_result({'status': 'never_seen', 'jev': {'mode': 'off', 'configured': False}}, 'doctor')]
        client.set_mode(self.state, 'shadow', provider='laya')
        with patch.dict(os.environ, {}, clear=True):
            local = dict(client.status(self.state), server=dict(checked=True, reachable=False))
        rendered += [entry.human_result(local, 'jev'), entry.human_result({'status': 'never_seen', 'jev': local}, 'doctor')]
        path = self.state / 'jev.json'
        path.write_text(json.dumps(dict(json.loads(path.read_text(encoding='utf-8')), mode='on')), encoding='utf-8')
        with patch.dict(os.environ, {}, clear=True):
            edited = client.status(self.state)
        rendered += [entry.human_result(edited, 'jev'), entry.human_result({'status': 'never_seen', 'jev': edited}, 'doctor')]
        for index in (0, 3, 5):
            self.assertEqual(rendered[index], rendered[index].encode('ascii', 'replace').decode('ascii'))
        ascii_stream = io.TextIOWrapper(io.BytesIO(), encoding='ascii', errors='strict')
        for index in (1, 2, 4, 6):
            # Every non-ASCII letter is one the fallback folds: an ASCII console never sees '?'.
            fallback = entry.safe_stream_text(rendered[index], ascii_stream)
            self.assertEqual(fallback, entry.turkish_to_ascii(rendered[index]))
            self.assertTrue(fallback.isascii())
        self.assertIn('Jev: acik', rendered[0])
        self.assertIn('otomatik bağlam: açık', rendered[1])
        self.assertIn('Akıllı bağlam desteği (Jev): kapalı', rendered[2])
        self.assertIn('Jev: golge (yalniz)', rendered[3])
        self.assertIn('Saglayici: laya (yerel, model multilingual)', rendered[3])
        self.assertIn('Anahtar: gerekmez', rendered[3])
        self.assertIn('Laya yalniz golge modda calisir', rendered[3])
        self.assertIn('Laya sunucusuna ulasilamadi', rendered[3])
        self.assertNotIn('TYPESAFE_API_KEY', rendered[3])
        self.assertNotIn('jev.json acik mod istiyor', rendered[3])
        self.assertIn('Akıllı bağlam desteği (Jev): gölge (yalnız), sağlayıcı: laya', rendered[4])
        # A hand-edited `on` is shown as shadow-only, with the reason, never as acik.
        self.assertIn('Jev: golge (yalniz)', rendered[5])
        self.assertIn('jev.json acik mod istiyor ama Laya yalniz golge modda calisir', rendered[5])
        self.assertNotIn('Jev: acik', rendered[5])
        self.assertIn('Akıllı bağlam desteği (Jev): gölge (yalnız), sağlayıcı: laya', rendered[6])

    def test_jev_status_and_doctor_report_context_mode_notice_when_not_turn(self):
        import beyin_v3_preferences as prefs
        prefs.save(self.vault, {'context_mode': 'session'})
        self.cli('jev', 'on', '--enable', 'auto_context')
        status = json.loads(self.cli('jev', 'status').stdout)
        self.assertIn('context_mode_notice', status)
        self.assertIn("Automatic context requires context_mode 'turn'", status['context_mode_notice'])
        doctor = json.loads(self.cli('doctor').stdout)
        self.assertIn('context_mode_notice', doctor['jev'])
        # When context_mode is turn, notice is not added
        prefs.save(self.vault, {'context_mode': 'turn'})
        status_turn = json.loads(self.cli('jev', 'status').stdout)
        self.assertNotIn('context_mode_notice', status_turn)
        doctor_turn = json.loads(self.cli('doctor').stdout)
        self.assertNotIn('context_mode_notice', doctor_turn['jev'])

    def test_jev_off_and_status_do_not_depend_on_a_valid_preferences_file(self):
        # The notice reads preferences only for advice: a key a newer version wrote (rollback) or a
        # hand-edited file must not turn the Jev off switch or status into an error.
        self.jev('on', '--enable', 'auto_context')
        (self.vault / '.beyin-preferences.json').write_text('{"context_mode": "session", "future_key": 1}\n',
                                                             encoding='utf-8')
        status = self.jev('status')
        self.assertNotIn('context_mode_notice', status)
        off = self.jev('off')
        self.assertEqual(off['mode'], 'off')
        self.assertTrue(off['changed'])


if __name__ == '__main__':
    unittest.main()
