#!/usr/bin/env python3
"""Default-off locks for the optional advisor: no config, no import, no network, no text."""
import argparse
import contextlib
import runpy
import io
import json
import os
from pathlib import Path
import socket
import sys
import time
import unittest
from unittest.mock import patch

from v3_in_process import fresh_runtime, run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, run_python

CLI = ROOT / 'scripts/beyin_v3.py'
ENTRY = ROOT / 'scripts/beyin_entry.py'
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_jev_client as client

# Distinctive markers: a leak into a file or a status payload is unmistakable.
KEY = 'MARKERFAKEKEYNEVERREAL'
QUERY = 'MARKERQUERYTEXT'
STATEMENT = 'MARKERSTATEMENTTEXT'


class JevToggleTest(unittest.TestCase):
    entry = runpy.run_path(str(ENTRY))

    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.log = self.state / 'jev-calls.jsonl'
        self.config = self.state / 'jev.json'
        self.env = isolated_env(self.root / 'home')
        self.calls = []

    def answer(self, *arguments, env=None, runner=run_here, code=0):
        result = runner(CLI, ['--vault', self.vault, '--state', self.state, *arguments], ROOT, env or self.env)
        self.assertEqual(result.returncode, code, result.stderr)
        return json.loads(result.stderr if code else result.stdout)

    def jev(self, *arguments, **options):
        return self.answer('jev', *arguments, **options)

    def refused(self, *arguments):
        return self.jev(*arguments, code=1)

    def client_status(self, **env):
        with patch.dict(os.environ, env, clear=True):
            return client.status(self.state)

    def human(self, current):
        """What the user reads about this state from `jev status` and from doctor."""
        return (self.entry['human_result'](current, 'jev'),
                self.entry['human_result']({'status': 'never_seen', 'jev': current}, 'doctor'))

    def assert_passage_notice(self, enabled):
        """The notice tells which text may leave, in both languages."""
        human = '\n'.join(self.entry['_human_texts']().jev_lines(enabled)).lower()
        for text in ('private notes are never sent', 'query-selected passage', 'any section'):
            self.assertIn(text, enabled['notice'].lower())
        for text in ('sorguya göre', 'herhangi bir bölümünden'):
            self.assertIn(text, human)

    def card(self):
        return dict(id='one', title='Sentetik', statement=STATEMENT, scope='user', domains=['demo'])

    def transport(self, endpoint, body, key, timeout):
        self.calls.append(body)
        return dict(answers={name: dict(type='score', score=1.5) for name in body['questions']},
                    usage=dict(input_tokens=7, output_tokens=2))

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

    def test_no_client_and_no_network_without_a_configuration(self):
        original = argparse.ArgumentParser.add_argument

        def inspect_choices(parser, *args, **kwargs):
            if kwargs.get('choices') is not None:
                tuple(kwargs['choices'])  # eager inspection in some Python releases
            return original(parser, *args, **kwargs)

        for mode in ('hook', 'doctor', 'eager'):
            with self.subTest(mode), fresh_runtime(ROOT, self.env, SCRIPTS), \
                    patch.object(socket.socket, 'connect') as connect, \
                    patch('urllib.request.OpenerDirector.open') as request, contextlib.redirect_stdout(io.StringIO()):
                args = ['--vault', str(self.vault), '--state', str(self.state)]
                if mode == 'hook':
                    import beyin_v3_hook as hook
                    for event in ('UserPromptSubmit', 'SessionStart'):
                        payload = dict(hook_event_name=event, prompt='kisa notlar', session_id='sentetik-oturum')
                        with patch.multiple(sys, argv=['hook', *args, '--harness', 'claude'],
                                            stdin=io.StringIO(json.dumps(payload))):
                            hook.main()
                else:
                    add = inspect_choices if mode == 'eager' else original
                    with patch.object(argparse.ArgumentParser, 'add_argument', add):
                        result, code = runpy.run_path(str(CLI))['main']([*args, 'doctor'], return_result=True)
                    self.assertEqual((code, result['jev']), (0, {'mode': 'off', 'configured': False}))
                    self.assertIs(result['automatic_model_calls'], False)
                self.assertFalse(self.config.exists())
                self.assertFalse({'beyin_v3_jev_client', 'beyin_v3_laya'} & sys.modules.keys())
                connect.assert_not_called()
                request.assert_not_called()

    def test_on_then_status_keeps_auto_context_off(self):
        self.assertTrue(self.jev('on', runner=run_python)['changed'])
        current = self.jev('status', runner=run_python)
        self.assertEqual((current['mode'], current['saved_mode']), ('on', 'on'))
        self.assertEqual(current['features'], dict(context=True, review=True, answer=True, auto_context=False))
        self.assertIs(current['automatic_model_calls'], False)
        self.assertNotIn('notice', current)
        self.assertIn('TYPESAFE_API_KEY', current['warning'])

    def test_auto_context_is_announced_and_off_keeps_the_feature_list(self):
        before = self.answer('doctor', runner=run_python)
        enabled = self.jev('on', '--enable', 'auto_context')
        after = self.answer('doctor')
        self.assertEqual((after['status'], after['jev']['mode']), (before['status'], 'on'))
        self.assertIs(after['automatic_model_calls'], True)
        self.assertIs(enabled['features']['auto_context'], True)
        self.assertIs(enabled['automatic_model_calls'], True)
        self.assert_passage_notice(enabled)
        disabled = self.jev('off')
        self.assertEqual(disabled['mode'], 'off')
        self.assertIs(disabled['features']['auto_context'], True)
        self.assertIs(disabled['automatic_model_calls'], False)
        self.assertNotIn('warning', disabled)

    def test_shadow_can_disable_features(self):
        result = self.jev('shadow', '--disable', 'answer', '--disable', 'review')
        self.assertEqual(result['mode'], 'shadow')
        self.assertIs(result['features']['answer'], False)
        self.assertIs(result['features']['review'], False)
        self.assertIs(result['features']['context'], True)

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
                error = self.refused(*arguments)
                self.assertEqual(error['message'], 'laya_shadow_only')
                self.assertIn('Laya yalnız gölge modda çalışır', error['hint'])
                self.assertIn('jev shadow --provider laya', error['hint'])
                self.assertIn('jev on --provider typesafe', error['hint'])
                self.assertTrue(self.entry['turkish_to_ascii'](error['hint']).isascii())
                self.assertFalse(self.config.exists())
                self.assertIn('laya_shadow_only', self.entry['human_result'](error, 'jev'))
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

    def test_write_is_atomic_private_and_keeps_hand_added_keys(self):
        self.state.mkdir()
        self.config.write_text('{"mode": "off", "timeout": 2}', encoding='utf-8')
        self.jev('on')
        supplied = json.loads(self.config.read_text(encoding='utf-8'))
        self.assertEqual((supplied['mode'], supplied['timeout']), ('on', 2))
        self.assertEqual(sorted(entry.name for entry in self.state.iterdir()), ['jev.json'])
        if os.name != 'nt':
            self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_broken_config_fails_the_command_and_is_left_untouched(self):
        self.state.mkdir()
        self.config.write_text('{bozuk', encoding='utf-8')
        self.assertEqual(self.refused('on')['message'], 'config_invalid')
        self.assertEqual(self.config.read_text(encoding='utf-8'), '{bozuk')

    def test_config_and_env_file_saved_with_a_utf8_bom_are_read(self):
        self.state.mkdir()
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

    def test_env_and_file_stop_calls_without_changing_the_saved_mode(self):
        client.set_mode(self.state, 'on', enable=['auto_context'])
        for name, env in (('env', dict(self.env, BEYIN_JEV_DISABLE='1')), ('file', self.env)):
            with self.subTest(switch=name):
                if name == 'file':
                    (self.state / 'jev.disabled').touch()
                current = self.jev('status', env=env)
                self.assertEqual((current['mode'], current['saved_mode']), ('off', 'on'))
                self.assertEqual((current['kill_switch'], current['kill_switch_source']), (True, name))
                for text in self.human(current):
                    self.assertEqual('bu kabuk' in text, name == 'env')
                    if name == 'env':
                        self.assertIn('yalnız onu taşıyan süreçleri durdurur', text)
                    self.assertNotIn('devam eder', text)
                with patch.dict(os.environ, dict(env, TYPESAFE_API_KEY=KEY), clear=True):
                    advice = client.evaluate(self.state, QUERY, [self.card()], transport=self.transport)
                self.assertEqual(advice['mode'], 'off')
        self.assertFalse(self.calls)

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

    def row(self, **values):
        row = dict(dict(purpose='retrieval', mode='on', at=round(time.time(), 3)), **values)
        return json.dumps(row).encode() + b'\n'

    def test_one_call_writes_one_counter_row_without_text_or_key(self):
        client.set_mode(self.state, 'on')
        present = self.client_status(TYPESAFE_API_KEY=KEY)
        self.assertIs(present['key_present'], True)
        self.assertIs(self.client_status()['key_present'], False)
        self.assertNotIn(KEY, json.dumps(present))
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
        self.state.mkdir()
        row = self.row()
        for start in (b'', b'\xef\xbb\xbf\xff\xfe\n'):  # the second one: a BOM and bytes that are not UTF-8
            with self.subTest(start=start):
                self.log.write_bytes(start + row * (client.LOG_LIMIT // len(row) + 50))
                before = self.log.stat().st_size
                self.assertGreater(before, client.LOG_LIMIT)
                client.log_event(self.state, dict(purpose='retrieval', mode='on'))
                self.assertLess(self.log.stat().st_size, before)
                self.assertGreater(self.client_status()['last_24h']['calls'], 0)
                for line in self.log.read_text(encoding='utf-8').splitlines():
                    self.assertIsInstance(json.loads(line), dict)

    def test_recent_reads_log_with_bom_and_invalid_utf8_byte(self):
        self.state.mkdir()
        self.log.write_bytes(b'\xef\xbb\xbf' + self.row(network_requests=1, latency_ms=100.0) + b'\xffbad-line\n'
                             + self.row(purpose='auto_context', cache_hit=True))
        summary = self.client_status()['last_24h']
        self.assertEqual((summary['calls'], summary['network_requests'], summary['cache_hits']), (2, 1, 1))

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
            fallback = self.entry['safe_stream_text'](text, ascii_stream)
            self.assertEqual(fallback, self.entry['turkish_to_ascii'](text))
            self.assertTrue(fallback.isascii())
        self.assertIn('Jev: açık', on[0])
        self.assertIn('otomatik bağlam: açık', on[1])
        self.assertIn('Akıllı bağlam desteği (Jev): kapalı', off[0])
        for words in ('laya (yerel, model multilingual)', 'Anahtar: gerekmez', 'ulaşılamadı'):
            self.assertIn(words, local[0])
        self.assertIn('sağlayıcı: laya', local[1])
        self.assertNotIn('TYPESAFE_API_KEY', local[0])
        self.assertNotIn('jev.json açık mod istiyor', local[0])
        self.assertIn('jev.json açık mod istiyor ama Laya yalnız gölge modda çalışır', edited[0])
        for text in local + edited:
            self.assertIn('gölge (yalnız)', text)
            self.assertNotIn('Jev: açık', text)

    def test_jev_status_and_doctor_report_context_mode_notice_when_not_turn(self):
        import beyin_v3_preferences as prefs
        self.jev('on', '--enable', 'auto_context')
        for mode in ('session', 'turn'):
            prefs.save(self.vault, {'context_mode': mode})
            for status in (self.jev('status'), self.answer('doctor')['jev']):
                self.assertEqual('context_mode_notice' in status, mode == 'session')
                if mode == 'session':
                    self.assertIn("requires context_mode 'turn'", status['context_mode_notice'])
        # Unknown preferences from a newer release must not break the off switch.
        (self.vault / '.beyin-preferences.json').write_text('{"context_mode": "session", "future_key": 1}\n',
                                                            encoding='utf-8')
        self.assertNotIn('context_mode_notice', self.jev('status'))
        off = self.jev('off')
        self.assertEqual((off['mode'], off['changed']), ('off', True))


if __name__ == '__main__':
    unittest.main()
