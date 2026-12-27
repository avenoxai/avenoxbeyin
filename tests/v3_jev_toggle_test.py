#!/usr/bin/env python3
"""Default-off locks for the optional advisor: no config, no import, no network, no text."""
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import sys
import time
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, run_python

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
    @classmethod
    def setUpClass(cls):
        cls.entry = load_module('v3_jev_toggle_entry', ENTRY)

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-jev-toggle-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.config = self.state / 'jev.json'
        self.env = isolated_env(self.root / 'home')
        self.calls = []

    def cli(self, *arguments, env=None, runner=run_here):
        return runner(CLI, ['--vault', self.vault, '--state', self.state, *arguments], ROOT, env or self.env)

    def answer(self, *arguments, **options):
        result = self.cli(*arguments, **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def jev(self, *arguments, **options):
        return self.answer('jev', *arguments, **options)

    def refused(self, *arguments, **options):
        result = self.cli('jev', *arguments, **options)
        self.assertEqual(result.returncode, 1)
        return json.loads(result.stderr)

    def wrapper(self, body, arguments):
        path = self.root / 'wrapper.py'
        path.write_text(body, encoding='utf-8')
        result = run_python(path, arguments, ROOT, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        text = result.stdout.decode('utf-8', errors='replace')
        self.assertIn('REPORT:', text, text)
        return json.loads(text.split('REPORT:', 1)[1])

    def client_status(self, **env):
        with patch.dict(os.environ, env, clear=True):
            return client.status(self.state)

    def human(self, current):
        """What the user reads about this state from `jev status` and from doctor."""
        return (self.entry.human_result(current, 'jev'),
                self.entry.human_result({'status': 'never_seen', 'jev': current}, 'doctor'))

    def assert_passage_notice(self, enabled):
        """The notice tells which text may leave, in both languages."""
        human = '\n'.join(self.entry.jev_lines(enabled)).lower()
        for text, said, unsaid in (
                (enabled['notice'].lower(), ('private notes are never sent', 'query-selected passage', 'any section'),
                 'first 600'),
                (human, ('sorguya göre', 'herhangi bir bölümünden'), 'ilk 600')):
            for words in said:
                self.assertIn(words, text)
            self.assertNotIn(unsaid, text)

    def card(self):
        return dict(id='one', title='Sentetik', statement=STATEMENT, scope='user', domains=['demo'])

    def transport(self, endpoint, body, key, timeout):
        self.calls.append(body)
        return dict(answers={name: dict(type='score', score=1.5) for name in body['questions']},
                    usage=dict(input_tokens=7, output_tokens=2))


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
    def test_hook_without_config_never_imports_the_client(self):
        report = self.wrapper(HOOK_WRAPPER, [SCRIPTS, HOOK, self.vault, self.state])
        self.assertEqual(report['modules'], [])
        self.assertFalse(self.config.exists())

    def test_doctor_without_config_reports_off_without_importing_the_client(self):
        # Exercise eager choices inspection even on older argparse versions.
        inspecting = DOCTOR_WRAPPER.replace("buffer = io.StringIO()", """
import argparse
original = argparse.ArgumentParser.add_argument
def inspect_choices(self, *args, **kwargs):
    if kwargs.get('choices') is not None:
        tuple(kwargs['choices'])
    return original(self, *args, **kwargs)
argparse.ArgumentParser.add_argument = inspect_choices
buffer = io.StringIO()
""")
        for name, wrapper in (('plain', DOCTOR_WRAPPER), ('inspecting', inspecting)):
            with self.subTest(name):
                report = self.wrapper(wrapper, [CLI, self.vault, self.state])
                self.assertEqual((report['code'], report['modules']), (0, []))
                self.assertEqual(report['result']['jev'], {'mode': 'off', 'configured': False})
                self.assertIs(report['result']['automatic_model_calls'], False)

    def test_doctor_status_field_ignores_the_advisor(self):
        before = self.answer('doctor', runner=run_python)
        self.jev('on', '--enable', 'auto_context')
        after = self.answer('doctor')
        self.assertEqual(after['status'], before['status'])
        self.assertEqual(after['jev']['mode'], 'on')
        self.assertIs(after['automatic_model_calls'], True)


class ModeCommandTest(JevToggleTestCase):
    def test_on_then_status_keeps_auto_context_off(self):
        self.assertTrue(self.jev('on', runner=run_python)['changed'])
        current = self.jev('status', runner=run_python)
        self.assertEqual((current['mode'], current['saved_mode']), ('on', 'on'))
        self.assertEqual(current['features'], dict(context=True, review=True, answer=True, auto_context=False))
        self.assertIs(current['automatic_model_calls'], False)
        self.assertNotIn('notice', current)
        self.assertIn('TYPESAFE_API_KEY', current['warning'])

    def test_auto_context_is_announced_and_off_keeps_the_feature_list(self):
        enabled = self.jev('on', '--enable', 'auto_context')
        self.assertIs(enabled['features']['auto_context'], True)
        self.assertIs(enabled['automatic_model_calls'], True)
        self.assert_passage_notice(enabled)
        disabled = self.jev('off', runner=run_python)
        self.assertEqual(disabled['mode'], 'off')
        self.assertIs(disabled['features']['auto_context'], True)
        self.assertIs(disabled['automatic_model_calls'], False)
        self.assertNotIn('warning', disabled)

    def test_shadow_can_disable_one_feature(self):
        result = self.jev('shadow', '--disable', 'answer', runner=run_python)
        self.assertEqual(result['mode'], 'shadow')
        self.assertIs(result['features']['answer'], False)
        self.assertIs(result['features']['context'], True)

    def test_cli_feature_choices_mirror_the_client(self):
        cli = load_module('v3_jev_toggle_cli', CLI)
        self.assertEqual(cli.JEV_FEATURES, client.FEATURES)
        self.assertEqual(cli.JEV_PROVIDERS, client.PROVIDERS)
        self.assertEqual(cli.LAYA_MODELS, laya.CHECKPOINTS)


class LayaCommandTest(JevToggleTestCase):
    def test_laya_needs_no_typesafe_key_and_names_the_local_server(self):
        result = self.jev('shadow', '--provider', 'laya')
        self.assertEqual((result['provider'], result['mode'], result['shadow_only']), ('laya', 'shadow', True))
        self.assertNotIn('warning', result)
        for words in ('http://127.0.0.1:8765', 'LAYA_HOST=127.0.0.1', 'shadow-only'):
            self.assertIn(words, result['provider_notice'])
        enabled = self.jev('shadow', '--enable', 'auto_context')
        self.assertIn('local Laya server', enabled['notice'])
        self.assertIn('never change the context', enabled['notice'])
        self.assert_passage_notice(enabled)
        back = self.jev('on', '--provider', 'typesafe')
        self.assertIn('TYPESAFE_API_KEY', back['warning'])
        self.assertIn('laya', json.loads(self.config.read_text(encoding='utf-8')))

    def test_option_errors_exit_one_without_writing(self):
        for arguments, message in (
                (('status', '--provider', 'laya'), 'status'), (('status', '--model', 'english'), 'status'),
                (('status', '--enable', 'context'), 'status'),
                (('shadow', '--model', 'english'), 'laya_option_requires_laya_provider'),
                (('on', '--check'), '--check'),
                (('shadow', '--provider', 'laya', '--base-url', 'http://localhost:8765'), 'laya_option_invalid')):
            with self.subTest(arguments=arguments):
                error = self.refused(*arguments)
                self.assertIn(message, error['message'])
                self.assertNotIn('hint', error)
                self.assertFalse(self.config.exists())

    def test_on_with_laya_is_refused_with_a_code_and_a_turkish_hint(self):
        for arguments in (('on', '--provider', 'laya'),
                          ('on', '--provider', 'laya', '--model', 'english', '--enable', 'auto_context')):
            with self.subTest(arguments=arguments):
                error = self.refused(*arguments, runner=run_python)
                self.assertEqual(error['message'], 'laya_shadow_only')
                self.assertIn('jev shadow --provider laya', error['hint'])
                self.assertIn('jev on --provider typesafe', error['hint'])
                self.assertTrue(self.entry.turkish_to_ascii(error['hint']).isascii())
                self.assertFalse(self.config.exists())
                human = self.entry.human_result(error, 'jev')
                self.assertTrue(human.startswith('İşlem tamamlanamadı: laya_shadow_only\n'
                                                 'Laya yalnız gölge modda çalışır'), human)
        self.jev('shadow', '--provider', 'laya')
        before = self.config.read_bytes()
        self.assertEqual(self.refused('on')['message'], 'laya_shadow_only')
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(self.jev('on', '--provider', 'typesafe')['mode'], 'on')

    def test_check_probes_only_a_configured_laya(self):
        self.jev('shadow')
        self.assertEqual(self.jev('status', '--check')['server'], dict(checked=False, reason='not_applicable'))
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            closed = 'http://127.0.0.1:%d' % probe.getsockname()[1]
        self.jev('shadow', '--provider', 'laya', '--base-url', closed, '--model', 'english')
        status = self.jev('status', '--check')
        self.assertEqual(status['laya']['model'], 'english')
        self.assertIs(status['server']['checked'], True)
        self.assertIs(status['server']['reachable'], False)
        self.assertIs(status['server']['pinned_model_loaded'], False)
        self.assertNotIn('server', self.jev('status'))


class ConfigFileTest(JevToggleTestCase):
    def setUp(self):
        super().setUp()
        self.state.mkdir(parents=True)

    def test_write_is_atomic_private_and_keeps_hand_added_keys(self):
        self.config.write_text('{"mode": "off", "timeout": 2}', encoding='utf-8')
        self.jev('on')
        supplied = json.loads(self.config.read_text(encoding='utf-8'))
        self.assertEqual((supplied['mode'], supplied['timeout']), ('on', 2))
        self.assertEqual(sorted(entry.name for entry in self.state.iterdir()), ['jev.json'])
        if os.name != 'nt':
            self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_broken_config_fails_the_command_and_is_left_untouched(self):
        self.config.write_text('{bozuk', encoding='utf-8')
        self.assertEqual(self.refused('on')['message'], 'config_invalid')
        self.assertEqual(self.config.read_text(encoding='utf-8'), '{bozuk')

    def test_config_and_env_file_saved_with_a_utf8_bom_are_read(self):
        # Windows PowerShell 5.1 `Set-Content -Encoding utf8` starts a file with a BOM.
        env_file = self.root / 'anahtar.env'
        env_file.write_bytes(b'\xef\xbb\xbfTYPESAFE_API_KEY=uydurma-anahtar-000000\r\n')
        self.config.write_bytes(b'\xef\xbb\xbf' + json.dumps(dict(mode='shadow', env_file=str(env_file))).encode())
        current = self.client_status()
        self.assertTrue(current['config_valid'])
        self.assertEqual(current['saved_mode'], 'shadow')
        self.assertTrue(current['key_present'])
        self.assertEqual(client.set_mode(self.state, 'off')['saved_mode'], 'off')
        self.assertEqual(json.loads(self.config.read_text(encoding='utf-8'))['env_file'], str(env_file))


class KillSwitchTest(JevToggleTestCase):
    def assert_killed(self, current, saved_mode, source):
        self.assertEqual((current['mode'], current['saved_mode']), ('off', saved_mode))
        self.assertEqual((current['kill_switch'], current['kill_switch_source']), (True, source))

    def test_env_and_file_stop_calls_without_changing_the_saved_mode(self):
        client.set_mode(self.state, 'on')
        for name, environment in (('env', {'BEYIN_JEV_DISABLE': '1'}), ('file', {})):
            with self.subTest(switch=name):
                if name == 'file':
                    (self.state / 'jev.disabled').write_text('', encoding='utf-8')
                current = self.client_status(**environment)
                self.assert_killed(current, 'on', name)
                with patch.dict(os.environ, dict(environment, TYPESAFE_API_KEY=KEY), clear=True):
                    advice = client.evaluate(self.state, QUERY, [self.card()], transport=self.transport)
                self.assertEqual(advice['mode'], 'off')
        self.assertFalse(self.calls)

    def test_status_says_when_the_kill_switch_holds_only_in_this_process(self):
        # A hook started without BEYIN_JEV_DISABLE still calls; status must not read as the state's mode.
        client.set_mode(self.state, 'shadow', enable=['auto_context'])
        current = self.jev('status', env=dict(self.env, BEYIN_JEV_DISABLE='1'))
        self.assert_killed(current, 'shadow', 'env')
        status, doctor = self.human(current)
        self.assertIn('Acil kapatma: açık (yalnız bu kabuk', status)
        self.assertIn('yalnız bu kabukta', doctor)
        for text in (status, doctor):
            self.assertIn('yalnız onu taşıyan süreçleri durdurur', text)
            # Whether another hook calls depends on its own environment and features: claim nothing about it.
            self.assertNotIn('devam eder', text)
        (self.state / 'jev.disabled').write_text('', encoding='utf-8')
        current = self.jev('status')
        self.assert_killed(current, 'shadow', 'file')
        self.assertNotIn('bu kabuk', ''.join(self.human(current)))

    def test_one_status_reads_the_kill_switch_once(self):
        # jev.disabled can appear or go between two reads; one answer must not contradict itself.
        client.set_mode(self.state, 'shadow', enable=['auto_context'])
        real_exists, answers = Path.exists, iter([False, True] * 10)

        def flickering(path, *arguments, **keywords):
            return next(answers) if path.name == 'jev.disabled' else real_exists(path, *arguments, **keywords)
        with patch.object(Path, 'exists', flickering):
            current = self.client_status()
        self.assertEqual(current['kill_switch'], current['kill_switch_source'] is not None)
        self.assertEqual(current['mode'] == 'off', current['kill_switch'])
        self.assertEqual(current['automatic_model_calls'], not current['kill_switch'])

    def test_disabled_feature_returns_off_before_any_call(self):
        client.set_mode(self.state, 'on', disable=['answer'])
        item = dict(id='a', claim='Sentetik iddia.', quotes=[STATEMENT], context=[])
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': KEY}, clear=True):
            advice = client.evaluate(self.state, '', [item], purpose='answer_check', transport=self.transport)
        self.assertEqual(advice['mode'], 'off')
        self.assertIn('feature_disabled', advice['diagnostics'])
        self.assertFalse(self.calls)


class CallLogTest(JevToggleTestCase):
    def setUp(self):
        super().setUp()
        self.state.mkdir(parents=True)
        self.log = self.state / 'jev-calls.jsonl'

    def row(self, **values):
        row = dict(dict(purpose='retrieval', mode='on', at=round(time.time(), 3)), **values)
        return json.dumps(row).encode() + b'\n'

    def test_one_call_writes_one_counter_row_without_text_or_key(self):
        client.set_mode(self.state, 'on')
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': KEY}, clear=True):
            advice = client.evaluate(self.state, QUERY, [self.card()], transport=self.transport)
        self.assertFalse(advice['degraded'], advice['diagnostics'])
        self.assertEqual(len(self.calls), 1)
        raw = self.log.read_text(encoding='utf-8')
        row, = [json.loads(line) for line in raw.splitlines() if line.strip()]
        self.assertEqual((row['purpose'], row['input_tokens']), ('retrieval', 7))
        for marker in (QUERY, STATEMENT, KEY):
            self.assertNotIn(marker, raw)

    def test_oversized_log_shrinks_and_stays_valid_jsonl(self):
        row = self.row()
        for start in (b'', b'\xef\xbb\xbf\xff\xfe\n'):  # the second one: a BOM and bytes that are not UTF-8
            with self.subTest(start=start):
                self.log.write_bytes(start + row * (client.LOG_LIMIT // len(row) + 50))
                before = self.log.stat().st_size
                self.assertGreater(before, client.LOG_LIMIT)
                client.log_event(self.state, dict(purpose='retrieval', mode='on'))
                self.assertLess(self.log.stat().st_size, before)
                self.assertGreater(client._recent(self.state)['calls'], 0)
                for line in self.log.read_text(encoding='utf-8').splitlines():
                    self.assertIsInstance(json.loads(line), dict)

    def test_recent_reads_log_with_bom_and_invalid_utf8_byte(self):
        self.log.write_bytes(b'\xef\xbb\xbf' + self.row(network_requests=1, latency_ms=100.0) + b'\xffbad-line\n'
                             + self.row(purpose='auto_context', cache_hit=True))
        summary = client._recent(self.state)
        self.assertEqual((summary['calls'], summary['network_requests'], summary['cache_hits']), (2, 1, 1))


class StatusReportTest(JevToggleTestCase):
    def test_key_presence_is_reported_but_never_the_value(self):
        client.set_mode(self.state, 'shadow')
        present = self.client_status(TYPESAFE_API_KEY=KEY)
        self.assertIs(present['key_present'], True)
        self.assertIs(self.client_status()['key_present'], False)
        self.assertNotIn(KEY, json.dumps(present))

    def test_human_output_is_plain_turkish_for_jev_and_doctor(self):
        client.set_mode(self.state, 'on', enable=['auto_context'])
        on = self.human(dict(self.client_status(), notice='auto_context', warning='key'))
        off = self.human({'mode': 'off', 'configured': False})[1:]
        client.set_mode(self.state, 'shadow', provider='laya')
        local = self.human(dict(self.client_status(), server=dict(checked=True, reachable=False)))
        saved = json.loads(self.config.read_text(encoding='utf-8'))
        self.config.write_text(json.dumps(dict(saved, mode='on')), encoding='utf-8')
        edited = self.human(self.client_status())
        ascii_stream = io.TextIOWrapper(io.BytesIO(), encoding='ascii', errors='strict')
        for text in on + off + local + edited:
            # Every non-ASCII letter is one the fallback folds: an ASCII console never sees '?'.
            fallback = self.entry.safe_stream_text(text, ascii_stream)
            self.assertEqual(fallback, self.entry.turkish_to_ascii(text))
            self.assertTrue(fallback.isascii())
        self.assertIn('Jev: açık', on[0])
        self.assertIn('otomatik bağlam: açık', on[1])
        self.assertIn('Akıllı bağlam desteği (Jev): kapalı', off[0])
        for words in ('Jev: gölge (yalnız)', 'Sağlayıcı: laya (yerel, model multilingual)', 'Anahtar: gerekmez',
                      'Laya yalnız gölge modda çalışır', 'Laya sunucusuna ulaşılamadı'):
            self.assertIn(words, local[0])
        self.assertNotIn('TYPESAFE_API_KEY', local[0])
        self.assertNotIn('jev.json açık mod istiyor', local[0])
        # A hand-edited `on` is shown as shadow-only, with the reason, never as açık.
        self.assertIn('Jev: gölge (yalnız)', edited[0])
        self.assertIn('jev.json açık mod istiyor ama Laya yalnız gölge modda çalışır', edited[0])
        self.assertNotIn('Jev: açık', edited[0])
        for doctor in (local[1], edited[1]):
            self.assertIn('Akıllı bağlam desteği (Jev): gölge (yalnız), sağlayıcı: laya', doctor)

    def test_jev_status_and_doctor_report_context_mode_notice_when_not_turn(self):
        import beyin_v3_preferences as prefs
        self.jev('on', '--enable', 'auto_context')
        prefs.save(self.vault, {'context_mode': 'session'})
        self.assertIn("Automatic context requires context_mode 'turn'", self.jev('status')['context_mode_notice'])
        self.assertIn('context_mode_notice', self.answer('doctor')['jev'])
        prefs.save(self.vault, {'context_mode': 'turn'})
        self.assertNotIn('context_mode_notice', self.jev('status'))
        self.assertNotIn('context_mode_notice', self.answer('doctor')['jev'])
        # Preferences are read only for this advice: a key a newer version wrote (rollback) or a hand-edited
        # file must not turn the off switch or status into an error.
        (self.vault / '.beyin-preferences.json').write_text('{"context_mode": "session", "future_key": 1}\n',
                                                            encoding='utf-8')
        self.assertNotIn('context_mode_notice', self.jev('status'))
        off = self.jev('off')
        self.assertEqual((off['mode'], off['changed']), ('off', True))


if __name__ == '__main__':
    unittest.main()
