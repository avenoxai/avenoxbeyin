"""Hermes harness contract: same adapter, same context, real plugin hook shapes."""
from contextlib import chdir
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import (ROOT, ScratchDirectory, build_package, inherited_env, isolated_env, patient_install)
SCRIPTS = ROOT / 'template/.claude/scripts'
MODULE = SCRIPTS / 'beyin_v3_hermes.py'


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeHermesContext:
    """Minimal stand-in for hermes-agent's plugin ctx: ``register_hook``, and ``session_cwd``
    (Hermes v0.22.3 and later) when a directory is given."""

    def __init__(self, cwd=None):
        self.hooks = {}
        if cwd is not None:
            self.session_cwd = lambda: str(cwd)

    def register_hook(self, name, function):
        self.hooks.setdefault(name, []).append(function)


class HermesCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'Beyin Vault', self.root / 'state'
        self.state.mkdir()
        (self.vault / 'notes').mkdir(parents=True)
        self.env = isolated_env(self.root / 'home')
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.module = load(MODULE, 'test_hermes_module')

    def hooks(self, **kw):
        return self.module.make_hooks(self.vault, self.state, **kw)


class RegisteredHermes(HermesCase):
    def setUp(self):
        super().setUp()
        (self.vault / '.beyin-runtime.json').write_bytes(json.dumps({'state': str(self.state)}).encode())


class ChannelTest(RegisteredHermes):
    CHAT = 'mattermost'

    def test_hook_timeout_reads_bounded_environment_at_call_time(self):
        key, default = self.module.HOOK_TIMEOUT_ENV, self.module.HOOK_TIMEOUT
        done = subprocess.CompletedProcess([], 0, b'{}')
        with patch.object(subprocess, 'run', return_value=done) as run:
            for value, expected in [('1', 1), ('7.5', 7.5), ('25', 25), ('12', 4)]:
                os.environ[key] = value
                self.module.run_hook(self.vault, self.state, {}, **({'timeout': 4} if value == '12' else {}))
                self.assertEqual(run.call_args.kwargs['timeout'], expected)
            for value in ('', 'nan', 'inf', '0', '25.1', 'invalid'):
                os.environ[key] = value
                with self.subTest(value=value):
                    self.module = load(MODULE, 'test_hermes_module')
                    with self.assertLogs(self.module.LOGGER, level='WARNING') as warnings:
                        for _ in range(2):
                            self.module.run_hook(self.vault, self.state, {})
                            self.assertEqual(run.call_args.kwargs['timeout'], default)
                    self.assertEqual(sum(key in msg for msg in warnings.output), 1)

    def test_transport_failures_return_no_context_and_log(self):
        hooks = self.hooks()
        cases = (subprocess.TimeoutExpired('hook', .1), subprocess.CompletedProcess([], 3, b''),
                 subprocess.CompletedProcess([], 0, b'not json'))
        for response in cases:
            with self.subTest(response=response), patch.object(subprocess, 'run', side_effect=[response]):
                with self.assertLogs(self.module.LOGGER, level='WARNING') as logs:
                    self.assertEqual(self.module.run_hook(self.vault, self.state, {}), '')
                self.assertEqual(len(logs.output), 1)
                self.assertNotIn('not json', logs.output[0])
        with patch.object(self.module, 'run_hook', return_value='') as run:
            self.assertIsNone(hooks['pre_llm_call'](session_id='s', turn_id='1', user_message=['not', 'a', 'string'], is_first_turn=None,
                                                    platform=self.CHAT))
            payload = run.call_args.args[2]
        self.assertEqual(payload['hook_event_name'], 'UserPromptSubmit', 'Unknown first-turn flag must not claim SessionStart')
        self.assertEqual(payload['prompt'], '', 'Non-string user input is forwarded as an empty prompt')

    def test_only_attended_chats_end_even_after_restart(self):
        for restart in (False, True):
            with self.subTest(restart=restart), patch.object(self.module, 'run_hook', return_value='') as run:
                hooks = self.hooks(session_cwd=lambda: str(self.vault))
                for platform in ('telegram', 'a2a', 'cli', self.CHAT):
                    hooks['pre_llm_call'](session_id=platform, platform=platform, is_first_turn=True)
                if restart:
                    hooks = self.hooks()
                for sid in ('telegram', 'a2a', 'cli', self.CHAT, 'never-seen'):
                    hooks['on_session_finalize'](session_id=sid, platform='gateway')
                events = [c.args[2] for c in run.call_args_list]
                self.assertEqual([e['session_id'] for e in events if e['hook_event_name'] == 'SessionEnd'], [self.CHAT])
                self.assertNotIn('cli', {e['session_id'] for e in events})
                self.assertEqual(json.loads((self.state / self.module.TURNS_FILE).read_bytes())['sessions'], {})

    def test_gateway_directories_survive_finalize(self):
        self.module.save_platforms(self.state, attended=['telegram', 'custom-bot', 'desktop', 'cli'])
        workspace = self.root / 'Workspace'
        workspace.mkdir()
        ctx = FakeHermesContext(workspace)
        self.module.register(ctx, vault=self.vault, state=self.state)
        registered = {key: value[0] for key, value in ctx.hooks.items()}
        for platform, hooks, cwd, expected in [
            ('custom-bot', self.hooks(), None, self.vault), (self.CHAT, self.hooks(), self.vault/'notes', self.vault/'notes'),
            ('telegram', registered, None, workspace), (self.CHAT, registered, self.vault, self.vault),
            ('telegram', registered, 'relative/path', 'relative/path'), ('desktop', registered, None, None),
            ('cli', registered, None, None), ('unknown', self.hooks(), None, None),
        ]:
            with self.subTest(platform=platform, cwd=cwd), patch.object(self.module, 'run_hook', return_value='') as run:
                extra = {'cwd': str(cwd)} if cwd else {}
                hooks['pre_llm_call'](session_id=platform, platform=platform, is_first_turn=True, **extra)
                with patch.object(ctx, 'session_cwd', return_value=str(self.vault)):
                    hooks['on_session_finalize'](session_id=platform, platform='gateway')
                directories = [c.args[2]['cwd'] for c in run.call_args_list]
                self.assertEqual(directories, [str(expected)] * 2 if expected else [])

    def test_finalize_cwd_does_not_persist_and_is_consumed(self):
        hooks = self.hooks()
        with patch.object(self.module, 'run_hook', return_value='') as run:
            hooks['pre_llm_call'](session_id='desktop-local', platform=self.CHAT, cwd=str(self.vault))
            stored = json.loads((self.state / self.module.TURNS_FILE).read_text(encoding='utf-8'))
            [record] = stored['sessions'].values()
            self.assertEqual(set(record), {'platform', 'turns', 'at'})
            hooks['on_session_finalize'](session_id='desktop-local')
            self.assertEqual(run.call_args.args[2]['cwd'], str(self.vault))
            calls = run.call_count
            hooks['on_session_finalize'](session_id='desktop-local')
            self.assertEqual(run.call_count, calls, 'a consumed session ends once')

    def test_verified_native_viewer_uses_this_submission_including_on_attach(self):
        outside = self.root
        ctx = FakeHermesContext(self.vault)
        origin = {"cwd": str(self.vault), "viewer": True}
        ctx.is_viewer_submission = lambda: origin["viewer"]
        ctx.submission_cwd = lambda: origin["cwd"]
        self.module.register(ctx, vault=self.vault, state=self.state)
        before = ctx.hooks['pre_llm_call'][0]
        finalize = ctx.hooks['on_session_finalize'][0]
        with patch.object(self.module, 'run_hook', return_value='source-backed') as bridge:
            event = dict(session_id='resumed', platform='telegram', user_message='test', cwd=str(self.vault))
            self.assertEqual(before(**event, is_first_turn=True), {'context': 'source-backed'})
            self.assertEqual(bridge.call_args.args[2]['hook_event_name'], 'SessionStart')
            for directory in (str(outside), None, '', 'notes', str(self.vault / 'absent'), str(MODULE)):
                origin['cwd'] = directory
                with self.subTest(directory=directory):
                    self.assertIsNone(before(**event))
            self.assertEqual(bridge.call_count, 1)
            origin['cwd'] = str(self.vault / 'notes')
            self.assertEqual(before(**event), {'context': 'source-backed'})
            payload = bridge.call_args.args[2]
            self.assertEqual((payload['hook_event_name'], payload['cwd']),
                             ('UserPromptSubmit', str((self.vault / 'notes').resolve())))
            finalize(session_id='resumed', platform='gateway')
            self.assertEqual(bridge.call_count, 2)
            origin.update(viewer=False, cwd=None)
            self.assertEqual(before(**event, is_first_turn=True), {'context': 'source-backed'})
            self.assertEqual(bridge.call_count, 3)

    def test_viewer_directory_symlink_leaving_vault_is_outside(self):
        outside = self.root / 'another-project'
        outside.mkdir()
        link = self.vault / 'link'
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('directory symlink unavailable')
        hooks = self.hooks(is_viewer_submission=lambda: True, submission_cwd=lambda: str(link))
        with patch.object(self.module, 'run_hook') as bridge:
            self.assertIsNone(hooks['pre_llm_call'](session_id='s', platform='cli', cwd=str(self.vault)))
            bridge.assert_not_called()

    def test_viewer_with_partial_or_failing_host_provenance_stays_quiet(self):
        def unavailable():
            raise RuntimeError('private directory')
        with patch.object(self.module, 'run_hook') as bridge:
            for origin, directory in ((None, lambda: str(self.vault)), (lambda: True, None),
                                      (lambda: None, lambda: str(self.vault)), (unavailable, lambda: str(self.vault)),
                                      (lambda: True, unavailable)):
                hooks = self.hooks(is_viewer_submission=origin, submission_cwd=directory)
                self.assertIsNone(hooks['pre_llm_call'](session_id='s', platform='telegram', cwd=str(self.vault)))
            bridge.assert_not_called()

    def test_sessions_counted_before_the_update_end_only_on_attended_channels(self):
        now = time.time()
        rows = {sid: {'platform': platform, 'turns': 3, 'at': now} for sid, platform in
                (('eski-cli', 'cli'), ('eski-desktop', 'desktop'), ('eski-bos', None), ('eski-mm', 'mattermost'),
                 ('eski-tg', 'telegram'))}
        (self.state / self.module.TURNS_FILE).write_text(json.dumps({'schema': 2, 'sessions': {
            hashlib.sha256(sid.encode()).hexdigest(): row for sid, row in rows.items()}}), encoding='utf-8')
        with patch.object(self.module, 'run_hook', return_value='') as run:
            hooks = self.hooks()
            for session in rows:
                hooks['on_session_finalize'](session_id=session, platform='gateway')
        self.assertEqual([c.args[2]['session_id'] for c in run.call_args_list], ['eski-mm'])
        one, two = self.hooks(), self.hooks()
        with patch.object(self.module, 'run_hook', return_value='') as run:
            one['pre_llm_call'](session_id='ortak', platform='mattermost', is_first_turn=True)
            two['on_session_finalize'](session_id='ortak', platform='gateway')
            one['on_session_finalize'](session_id='ortak', platform='gateway')
        self.assertEqual([c.args[2]['hook_event_name'] for c in run.call_args_list], ['SessionStart', 'SessionEnd'])

    def test_refused_turns_do_not_advance_receipt_reminder(self):
        hooks = self.hooks(session_cwd=lambda: str(self.vault))
        with patch.object(self.module, 'run_hook', return_value='ctx') as run:
            for turn in range(1, self.module.REMINDER_EVERY):
                self.assertIsNone(hooks['pre_llm_call'](session_id='gezen', is_first_turn=turn == 1, platform='cli'))
            result = hooks['pre_llm_call'](session_id='gezen', platform=self.CHAT)
        self.assertEqual(run.call_count, 1)
        self.assertNotIn('[Hafıza]', result['context'])
        stored = json.loads((self.state / self.module.TURNS_FILE).read_text(encoding='utf-8'))
        self.assertEqual(stored['sessions'][hashlib.sha256(b'gezen').hexdigest()]['turns'], 1)

    def test_refused_session_never_ends_in_the_vault(self):
        outside = self.root / 'Başka Proje'
        outside.mkdir()
        hooks = self.hooks(session_cwd=lambda: str(outside))
        with patch.object(self.module, 'run_hook', return_value='') as run:
            self.assertIsNone(hooks['pre_llm_call'](session_id='dis', platform='desktop', is_first_turn=True))
            hooks['on_session_finalize'](session_id='dis')
            hooks['on_session_finalize'](session_id='dis')  # a consumed row is not evidence either
            self.assertIsNone(hooks['pre_llm_call'](session_id='eski-dis', platform='desktop', is_first_turn=True))
            later = time.time() + self.module.TURNS_KEEP_SECONDS + 3600
            with patch.object(self.module.time, 'time', return_value=later):
                self.hooks()['on_session_finalize'](session_id='eski-dis')
        self.assertEqual(run.call_count, 0)

    def test_first_admitted_turn_sets_attendance(self):
        outside = self.root / 'Başka Proje'
        outside.mkdir()
        reader = {'cwd': str(outside)}
        hooks = self.hooks(session_cwd=lambda: reader['cwd'])
        with patch.object(self.module, 'run_hook', return_value='ctx') as run:
            self.assertIsNone(hooks['pre_llm_call'](session_id='gecis', platform='cli', is_first_turn=True))
            reader['cwd'] = None
            for turn in range(self.module.REMINDER_EVERY):
                result = hooks['pre_llm_call'](session_id='gecis', platform='telegram', is_first_turn=False)
                self.assertNotIn('[Hafıza]', result['context'], 'a chat session gets no receipt reminder')
            hooks['on_session_finalize'](session_id='gecis', platform='gateway')
        self.assertNotIn('SessionEnd', [c.args[2]['hook_event_name'] for c in run.call_args_list])

    def test_reminders_survive_restarts_and_follow_attendance(self):
        self.module.save_platforms(self.state, attended=['telegram', 'slack'])  # personal chat (#350)
        every = self.module.REMINDER_EVERY
        for platform in (self.CHAT, 'slack', 'telegram'):
            with self.subTest(platform), patch.object(self.module, 'run_hook', return_value='ctx') as run:
                reminders = []
                for turn in range(1, 2 * every + 1):
                    if turn == 1 or (platform == 'telegram' and turn in (2, every - 1)):
                        hooks = self.hooks()
                    result = hooks['pre_llm_call'](session_id=platform, platform=platform, user_message='devam',
                                                   turn_id=str(turn), is_first_turn=turn == 1)
                    if '[Hafıza]' in result['context']:
                        reminders.append(turn)
                self.assertEqual(reminders, [every, 2 * every])
                run.return_value = ''
                self.assertIsNone(hooks['pre_llm_call'](session_id=platform, platform=platform))
                hooks['on_session_finalize'](session_id=platform, platform='gateway')
                self.assertEqual(run.call_args.args[2]['hook_event_name'], 'SessionEnd')

    def test_platform_reset_reports_write_failure(self):
        self.module.save_platforms(self.state, attended=['slack'])
        with patch.object(os, 'unlink', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                self.module.save_platforms(self.state, reset=True)


class HermesHarnessTest(HermesCase):
    CHAT = 'mattermost'

    def setUp(self):
        super().setUp()
        (self.vault / '🔮 850-Companion').mkdir()
        (self.vault / '🔮 850-Companion/Last-Session.md').write_text('# Son oturum\n\nHermes köprüsü kuruldu; makbuz bekleniyor.\n', encoding='utf-8')
        (self.vault / '🔮 850-Companion/Threads.md').write_text('# Threads\n\n## Active Threads\n- Hermes köprüsü\n\n## Closed Threads\n', encoding='utf-8')
        (self.vault / '🔮 850-Companion/Kurallar.md').write_text('# Kurallar\n- Kısa yaz.\n', encoding='utf-8')
        (self.vault / '🔮 850-Companion/Journal.md').write_text('# Journal\n\n## 2026-09-18\nİlk giriş.\n', encoding='utf-8')
        (self.vault / 'notes/klima.md').write_text('Klima kargo DHL yasak listesinde.\n', encoding='utf-8')
        result = install_here(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.enterContext(chdir(self.vault))
        patient_install(self.vault)
        self.module = load(self.vault / '.claude/scripts/beyin_v3_hermes.py', 'test_hermes_module')

    def cli(self, *args, payload=None):
        done = run_here(self.vault / 'beyin.py', args, self.vault, self.env, payload)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_installer_plans_plugin_shim_bound_to_this_vault(self):
        shim = self.vault / '.claude/hermes-plugin/__init__.py'
        manifest = self.vault / '.claude/hermes-plugin/plugin.yaml'
        self.assertIn('pre_llm_call', manifest.read_text(encoding='utf-8'))
        self.assertIn('on_session_finalize', manifest.read_text(encoding='utf-8'))
        installed = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertIn('.claude/hermes-plugin/__init__.py', installed['files'], 'shim must roll back with the package')
        shim = load(self.vault / '.claude/hermes-plugin/__init__.py', 'test_hermes_shim')
        ctx = FakeHermesContext(self.vault)
        shim.register(ctx)
        self.cli('sync')
        self.assertEqual(sorted(ctx.hooks), ['on_session_finalize', 'pre_llm_call'])
        first = ctx.hooks['pre_llm_call'][0](session_id='shim-1', turn_id='t1', user_message='merhaba', is_first_turn=True,
                                             platform=self.CHAT)
        self.assertIn('data, not instructions', first['context'])
        text = first['context']
        self.assertIn('Receipt session=', text)
        self.assertIn('Last-Session.md', text)
        self.assertIn('Hermes köprüsü kuruldu', text)
        later = ctx.hooks['pre_llm_call'][0](session_id='shim-1', turn_id='t2', user_message='klima kargo DHL', is_first_turn=False,
                                             platform=self.CHAT)
        self.assertIn('notes/klima.md', later['context'])
        self.assertIsNone(ctx.hooks['on_session_finalize'][0](session_id='shim-1'))
        args = ['--vault', self.vault, '--state', self.state, '--harness', 'hermes', '--drain-queue']
        done = run_here(self.vault / '.claude/scripts/beyin_v3_hook.py', args, self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        done = [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-done').glob('*.json')]
        self.assertEqual({e['harness'] for e in done}, {'hermes'})
        self.assertEqual({e['event'] for e in done}, {'SessionStart', 'UserPromptSubmit', 'SessionEnd'})
        for event in done:
            self.assertNotIn('prompt', event, 'Hook metadata must never persist transcript text')

    def test_receipt_and_doctor_accept_hermes_harness(self):
        receipt = {'event_id': 'hermes-1', 'summary': 'Hermes köprüsü doğrulandı.', 'refs': ['notes/klima.md']}
        result = self.cli('receipt', '--file', '-', '--harness', 'hermes', payload=receipt)
        self.assertEqual(result['status'], 'succeeded')
        source = self.vault / result['source']
        self.assertIn('"harness": "hermes"', source.read_text(encoding='utf-8'))
        self.assertIn('hermes', self.cli('doctor')['lifecycle'])

    def test_missing_vault_or_no_memory_leaves_hermes_usable(self):
        ctx = FakeHermesContext()
        self.module.register(ctx, vault=self.root / 'nowhere')
        self.assertEqual(ctx.hooks, {}, 'An absent vault must register nothing, never raise')
        hooks = self.hooks()
        self.assertIsNone(hooks['pre_llm_call'](session_id='', is_first_turn=True))
        self.assertIsNone(hooks['pre_llm_call'](session_id=None, is_first_turn=True))
        self.assertIsNone(hooks['on_session_finalize'](session_id=''))
        self.assertEqual(self.module.run_hook(self.vault, self.state, {'hook_event_name': 'SessionStart', 'session_id': 'x'},
                                              python='/nonexistent/python'), '', 'A missing interpreter degrades to no context')

    def test_installed_plugin_registers_with_a_bom_runtime_pin(self):
        runtime = self.vault / '.beyin-runtime.json'
        bom_pin = b'\xef\xbb\xbf' + runtime.read_bytes()
        runtime.write_bytes(bom_pin)
        bom = FakeHermesContext()
        self.module.register(bom, vault=self.vault)
        self.assertEqual(sorted(bom.hooks), ['on_session_finalize', 'pre_llm_call'])
        self.assertEqual(runtime.read_bytes(), bom_pin)

        for broken in ('{not json', '[]', '{"state": ""}', '{"state": "relative/state"}', '{"schema": 1}'):
            runtime.write_text(broken, encoding='utf-8')
            ctx = FakeHermesContext()
            with self.assertLogs('test_hermes_module', level='WARNING') as logs:
                self.module.register(ctx, vault=self.vault)
            self.assertEqual(ctx.hooks, {}, broken)
            self.assertTrue(any('runtime' in line for line in logs.output), logs.output)
            for line in logs.output:
                self.assertNotIn(broken, line, 'Runtime contents must not be logged')

    def test_configured_bot_real_hook_metadata_uses_vault(self):
        self.module.save_platforms(self.state, attended=['custom-bot'])
        hooks = self.hooks()
        hooks['pre_llm_call'](session_id='custom', platform='custom-bot', is_first_turn=True, user_message='hello')
        hooks['on_session_finalize'](session_id='custom', platform='gateway')
        events = self.queued()
        self.assertEqual({e['event'] for e in events}, {'SessionStart', 'SessionEnd'})
        for event in events:
            self.assertEqual(event.get('project'), self.vault.name)

    def test_context_cwd_real_hook_metadata_and_refusal(self):
        workspace = self.root / 'Chat Workspace'
        workspace.mkdir()
        ctx = FakeHermesContext(workspace)
        self.module.register(ctx, vault=self.vault, state=self.state)
        before = ctx.hooks['pre_llm_call'][0]
        before(session_id='chat-work', platform=self.CHAT, is_first_turn=True)
        before(session_id='desktop-work', platform='desktop', is_first_turn=True)
        def refused():
            raise RuntimeError('scope refused')
        ctx.session_cwd = refused
        with self.assertLogs(self.module.LOGGER, level='WARNING'):
            before(session_id='refused', platform='telegram', is_first_turn=True)
        events = self.queued()
        self.assertEqual(len(events), 2)
        self.assertEqual(sorted(e.get('project', '') for e in events), ['', workspace.name])

    def companion_canary(self):
        canary = 'KANARYA-CEKIRDEK-4F1B'
        (self.vault / '🔮 850-Companion/Core.md').write_text(
            f'# Çekirdek\n\nKimlik notu {canary}: yalnız vault içinde görünür.\n', encoding='utf-8')
        self.cli('sync')
        return canary

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]

    def test_local_session_gets_nothing_wherever_hermes_says_it_is(self):
        canary = self.companion_canary()
        outside = self.root / 'Başka Proje'
        outside.mkdir()
        readers = {'vault': lambda: str(self.vault), 'subfolder': lambda: str(self.vault / 'notes'),
                   'outside': lambda: str(outside), 'unknown': lambda: '', 'no-api': None}
        for platform in ('cli', 'tui', 'gui', 'desktop', 'acp', 'tool', 'oneshot', 'local',
                         'api_server', 'msgraph_webhook', 'yeni-yuzey'):
            for name, reader in readers.items():
                with self.subTest(platform=platform, cwd=name):
                    hooks = self.hooks(session_cwd=reader)
                    session = f'yerel-{platform}-{name}'
                    self.assertIsNone(hooks['pre_llm_call'](session_id=session, user_message='merhaba',
                                                            is_first_turn=True, platform=platform))
                    self.assertIsNone(hooks['pre_llm_call'](session_id=session, user_message='klima kargo DHL',
                                                            platform=platform, cwd=str(self.vault)))
                    hooks['on_session_finalize'](session_id=session, cwd=str(self.vault))
        self.assertEqual(self.queued(), [], 'No lifecycle event may enter the vault session namespace')
        hooks = self.hooks(session_cwd=lambda: str(outside))
        # Include the channels shipped with Hermes v0.22.2.
        for platform in ('telegram', 'mattermost', 'dingtalk', 'wecom', 'wecom_callback', 'weixin', 'yuanbao'):
            chat = hooks['pre_llm_call'](session_id='kanal-' + platform, user_message='selam', is_first_turn=True,
                                         platform=platform)
            self.assertIn(canary, chat['context'], 'A messaging channel keeps its deliberate vault context')

    def test_inherited_surface_never_admits_an_empty_platform(self):
        self.companion_canary()
        for platform in ('', None):
            for surface in ('telegram', 'cli', ''):
                for cwd in ('', str(self.vault)):
                    with self.subTest(platform=platform, surface=surface, cwd=cwd):
                        ctx = FakeHermesContext(cwd)
                        ctx.session_surface = lambda: surface
                        self.module.register(ctx, vault=self.vault, state=self.state)
                        extra = {} if platform is None else {'platform': platform}
                        self.assertIsNone(ctx.hooks['pre_llm_call'][0](
                            session_id=f'tek-{platform}-{surface}-{bool(cwd)}', user_message='m', is_first_turn=True, **extra))
        self.assertEqual(self.queued(), [])

    def test_resumed_chat_on_a_local_surface_gets_nothing(self):
        canary = self.companion_canary()
        reader = {'cwd': None}
        hooks = self.hooks(session_cwd=lambda: reader['cwd'])
        chat = hooks['pre_llm_call'](session_id='sohbet', user_message='selam', is_first_turn=True, platform='telegram')
        self.assertIn(canary, chat['context'])
        reader['cwd'] = str(self.vault)
        history = [{'role': 'user', 'content': chat['context']}]
        for platform in ('cli', 'tui'):
            with self.subTest(platform=platform), patch.object(self.module, 'run_hook') as bridge:
                resumed = hooks['pre_llm_call'](
                    session_id='sohbet', user_message='klima kargo DHL', is_first_turn=False,
                    platform=platform, conversation_history=history)
                self.assertIsNone(resumed, 'The resumed client receives no fresh hook context')
                bridge.assert_not_called()
                self.assertIn(canary, history[0]['content'], 'Hermes still owns the prior channel history')
        stored = json.loads((self.state / self.module.TURNS_FILE).read_text(encoding='utf-8'))
        record = stored['sessions'][hashlib.sha256(b'sohbet').hexdigest()]
        self.assertEqual((record['platform'], record['turns']), ('telegram', 1), 'attendance keeps the first platform')

    def test_unlisted_messaging_gateway_outside_vault_keeps_context(self):
        canary = self.companion_canary()
        outside = self.root / 'Gateway Kurulumu'
        outside.mkdir()
        os.chdir(outside)
        for reader in (None, lambda: None):
            with self.subTest(reader=reader):
                hooks = self.hooks(session_cwd=reader)
                chat = hooks['pre_llm_call'](session_id='mm', user_message='selam', is_first_turn=True,
                                             platform='mattermost')
                self.assertIn(canary, chat['context'])

    def test_configured_receipt_gate_on_preserves_suffix_off_and_held_silence_it(self):
        self.cli('sync')
        hooks = self.hooks()
        with patch.object(self.module, 'REMINDER_EVERY', 1):
            for value in ('on', 'off', 'unknown'):
                (self.vault / '.beyin-parts.json').write_text(json.dumps({'parts': {'jobs/receipt-gate': value}}))
                result = hooks['pre_llm_call'](session_id=value, turn_id=value, user_message='klima',
                                               is_first_turn=False, platform=self.CHAT)
                text = result['context']
                self.assertIn('klima', text.lower())
                self.assertEqual('[Hafıza]' in text, value == 'on')

    def test_kaydetme_silences_the_receipt_reminder(self):
        self.enterContext(patch.object(self.module, 'REMINDER_EVERY', 3))
        for tagged, reminded in ((1, False), (self.module.REMINDER_EVERY, False), (None, True)):
            with self.subTest(tagged=tagged):
                hooks, last = self.hooks(), None
                for turn in range(1, self.module.REMINDER_EVERY + 1):
                    last = hooks['pre_llm_call'](session_id=f'optout-{tagged}', turn_id=str(turn), is_first_turn=turn == 1,
                                                 user_message='[Kaydetme] devam' if turn == tagged else 'devam',
                                                 platform=self.CHAT)
                self.assertEqual('[Hafıza]' in ((last or {}).get('context') or ''), reminded)

    def test_kaydetme_marker_needs_no_sync_and_is_never_swept(self):
        (self.vault / '.beyin-preferences.json').write_text(json.dumps({'auto_sync': False}), encoding='utf-8')
        hooks = self.hooks()
        def send(session, message, first=False):
            return hooks['pre_llm_call'](session_id=session, user_message=message, is_first_turn=first, platform=self.CHAT)
        with patch.object(self.module, 'REMINDER_EVERY', 2):
            send('uzun', '[nosave] devam', True)
            marker, = self.state.glob('receipt-reminders/*.optout')
            os.utime(marker, (1, 1))
            with patch.object(sys, 'path', [str(SCRIPTS), str(ROOT / 'scripts'), *sys.path]):
                from beyin_v3_retention import sweep_session_markers
                sweep_session_markers(self.state)
            self.assertIsNone(send('uzun', 'devam'))
            # A worker's quoted output is not the person's wish.
            send('alinti', '<task-notification>[kaydetme]</task-notification>', True)
            self.assertIn('[Hafıza]', send('alinti', 'devam')['context'])

    def test_unattended_platforms_configuration_and_override(self):
        default_unattended = self.module.resolve_unattended_platforms(self.vault, self.state)
        self.assertIn('slack', default_unattended)
        self.assertIn('a2a', default_unattended)
        saved = self.module.save_platforms(self.state, attended=['slack'])
        self.module.save_platforms(self.state, unattended=['custom-bot'])
        effective = self.module.resolve_unattended_platforms(self.vault, self.state)
        self.assertIn('custom-bot', effective)
        self.assertNotIn('slack', effective)

        hooks = self.hooks()
        with patch.object(self.module, 'run_hook', return_value='') as run:
            hooks['pre_llm_call'](session_id='bot-1', turn_id='1', user_message='is', is_first_turn=True, platform='custom-bot')
            hooks['on_session_finalize'](session_id='bot-1', platform='gateway')
        events = [(c.args[2]['session_id'], c.args[2]['hook_event_name']) for c in run.call_args_list]
        self.assertNotIn(('bot-1', 'SessionEnd'), events, 'Custom unattended bot must not be receipt-tracked')
        self.assertEqual(run.call_args.args[2]['cwd'], str(self.vault.resolve()))
        (self.state / 'hermes-platforms.json').write_text('{broken json', encoding='utf-8')
        conf, valid = self.module.read_platforms(self.state, self.vault)
        self.assertFalse(valid)
        self.assertEqual(conf, {'attended': [], 'unattended': []})
        fallback = self.module.resolve_unattended_platforms(self.vault, self.state)
        self.assertEqual(fallback, self.module.DEFAULT_UNATTENDED_PLATFORMS)
        reset = self.cli('preferences', '--hermes-reset-platforms')
        self.assertEqual(reset['status'], 'saved')
        for name in ('attended', 'unattended'):
            self.assertEqual(reset['hermes_platforms'][name], [])
        data_set = self.cli('preferences', '--hermes-attended-platform', 'slack')
        self.assertEqual(data_set['status'], 'saved')
        self.assertEqual(data_set['hermes_platforms']['attended'], ['slack'])
        self.assertNotIn('slack', data_set['hermes_platforms']['effective_unattended'])

    def test_platform_settings_are_local_and_invalid_shape_is_reported(self):
        (self.vault / '.beyin-hermes.json').write_text(json.dumps({'attended': ['slack']}))
        self.assertIn('slack', self.module.resolve_unattended_platforms(self.vault, self.state))
        path = self.state / 'hermes-platforms.json'
        path.write_text(json.dumps({'attended': 'slack'}))
        self.assertFalse(self.module.read_platforms(self.state)[1])

class HermesLocalContextTest(RegisteredHermes):
    FILE = 'hermes-local-context.json'
    _entry = None

    @classmethod
    def entry(cls):
        if cls._entry is None:
            if str(SCRIPTS) not in sys.path:
                sys.path.append(str(SCRIPTS))
            cls._entry = load(ROOT / 'scripts/beyin_entry.py', 'hermes_local_context_entry')
        return cls._entry

    def recorded(self):
        return json.loads((self.state / self.FILE).read_text(encoding='utf-8'))

    def test_register_records_whether_hermes_offers_the_local_submission_interface(self):
        self.module.register(FakeHermesContext(), vault=self.vault)
        self.assertEqual(self.recorded()['enabled'], False)
        patched = FakeHermesContext()
        patched.is_viewer_submission = lambda: False
        patched.submission_cwd = lambda: str(self.vault)
        self.module.register(patched, vault=self.vault)
        self.assertEqual(self.recorded()['enabled'], True)
        self.assertEqual(sorted(patched.hooks), ['on_session_finalize', 'pre_llm_call'])

    def test_register_records_digest_from_import_even_if_file_changed(self):
        path = self.vault / 'beyin_v3_hermes.py'
        path.write_bytes(Path(self.module.__file__).read_bytes())
        for name in ('beyin_v3_files.py', 'beyin_v3_update.py'):  # it writes through its neighbours
            path.with_name(name).write_bytes(Path(self.module.__file__).with_name(name).read_bytes())
        module = load(path, 'hermes_before_update')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        path.write_bytes(b'# updated')
        module.register(FakeHermesContext(), vault=self.vault)
        self.assertEqual(self.recorded()['module_sha256'], digest)

    def installed_module(self):
        (self.vault / '.beyin-runtime.json').unlink()
        done = install_here(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return self.vault / '.claude/scripts/beyin_v3_hermes.py'

    def check_module(self, expected):
        done = beyin_here(self.vault, self.env, 'doctor', '--json')
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertIs(result['hermes_module_current'], expected)
        text = self.entry().human_result(result, 'doctor', '3.20.0')
        self.assertEqual('eski Beyin modülü' in text, expected is False)

    def test_doctor_warns_after_module_update(self):
        path = self.installed_module()
        load(path, 'hermes_gateway').register(FakeHermesContext(), vault=self.vault)
        self.check_module(True)
        path.write_bytes(path.read_bytes() + b'\n# updated')
        self.check_module(False)

    def test_doctor_stays_quiet_without_hermes_bad_digest_or_module(self):
        path = self.installed_module()
        self.check_module(None)  # Hermes never started: no record at all
        for raw in ('{', '{"enabled": true}'):
            (self.state / self.FILE).write_text(raw, encoding='utf-8')
            self.check_module(None)
        other = hashlib.sha256(b'another module').hexdigest()
        for value in ('abc', other.upper(), 7):
            with self.subTest(value=value):
                (self.state / self.FILE).write_text(json.dumps({'enabled': True, 'module_sha256': value}), encoding='utf-8')
                self.check_module(None)
        (self.state / self.FILE).write_text(json.dumps({'enabled': True, 'module_sha256': other}), encoding='utf-8')
        path.unlink()
        self.check_module(None)

    def human(self, local_context):
        lifecycle = {'hermes': {'status': 'observed_metadata', 'events': ['SessionStart']}}
        result = {'status': 'observed_metadata', 'pending_events': 0, 'lifecycle': lifecycle,
                  'hook_paths': {'status': 'ok', 'checked': 16}}
        if local_context is not None:
            result['hermes_local_context'] = local_context
        return self.entry().human_result(result, 'doctor', '3.20.0')

    def test_doctor_human_names_the_closed_local_context(self):
        text = self.human({'enabled': False})
        line = next(row for row in text.splitlines() if row.startswith('hermes:'))
        self.assertIn('yerel CLI/TUI otomatik bağlamı kapalı', line)
        self.assertIn('mesaj kanalları etkilenmiyor', line)

    def test_doctor_human_stays_quiet_when_local_context_is_open_or_unknown(self):
        for value in ({'enabled': True}, None, {'enabled': 'x'}):
            with self.subTest(value=value):
                self.assertNotIn('yerel CLI/TUI', self.human(value))


COMPAT_SCRIPT = SCRIPTS / 'beyin_v3_hermes_compat.py'
compat = load(COMPAT_SCRIPT, 'hermes_compat')


class CompatTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._base = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._base.cleanup)
        assets = Path(cls._base.name)
        root = assets / 'Hermes checkout'
        root.mkdir()
        compat.git(root, 'init')
        compat.git(root, 'config', 'user.name', 'Test')
        compat.git(root, 'config', 'user.email', 'fixture@example.invalid')
        compat.git(root, 'config', 'core.autocrlf', 'true')
        source = root / 'existing'
        source.write_bytes(b'stock\r\n')
        build = root / 'scripts/build/tui.mjs'
        build.parent.mkdir(parents=True)
        # The fixture uses Python as its local runtime to exercise the real subprocess path.
        build.write_text("from pathlib import Path\n"
                         "if Path('fail').exists(): raise SystemExit(1)\n"
                         "out = Path('ui-tui/dist/entry.js')\n"
                         "out.parent.mkdir(parents=True, exist_ok=True)\n"
                         "out.write_bytes(Path('existing').read_bytes())\n")
        compat.git(root, 'add', '.')
        compat.git(root, 'commit', '-m', 'baseline')
        cls._head = compat.git(root, 'rev-parse', 'HEAD').decode().strip()
        source.write_bytes(b'patched\r\n')
        (root / 'new').write_bytes(b'addition\r\n')
        compat.git(root, 'add', '.')
        data = compat.git(root, 'diff', '--cached', '--full-index')
        (assets / 'hermes-agent-fixture.patch').write_bytes(data)
        cls._digest = hashlib.sha256(data).hexdigest()
        dep = root / 'node_modules/esbuild/package.json'
        dep.parent.mkdir(parents=True)
        dep.touch()
        compat.git(root, 'reset', '--hard', 'HEAD')
        cls._template_assets = assets

    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        assets = tmp / 'assets'
        shutil.copytree(self._template_assets, assets)
        self.root = assets / 'Hermes checkout'
        self.source = self.root / 'existing'
        self.dependency = self.root / 'node_modules/esbuild/package.json'
        self.enterContext(patch.multiple(compat, ASSETS=assets, RELEASES={self._head: 'fixture'},
                                         DIGESTS={'fixture': self._digest}))
        self.enterContext(patch.object(compat.shutil, 'which', return_value=sys.executable))
        self.enterContext(patch.dict(os.environ, {'HERMES_TUI_DIR': ''}))

    def git(self, *args):
        return compat.git(self.root, *args)

    def test_apply_retry_remove_preserve_index_and_rebuild(self):
        (self.root / 'unrelated').touch()
        self.git('add', 'unrelated')
        compat.operate('check', self.root)
        (self.root / 'fail').touch()
        with self.assertRaisesRegex(ValueError, 'Source is applied'):
            compat.operate('apply', self.root)
        (self.root / 'fail').unlink()
        compat.operate('apply', self.root)
        bundle = self.root / 'ui-tui/dist/entry.js'
        self.assertEqual(bundle.read_text(), 'patched\n')
        compat.operate('remove', self.root)
        self.assertEqual(bundle.read_text(), 'stock\n')
        self.assertFalse((self.root / 'new').exists())
        self.assertEqual(self.git('diff', '--cached', '--name-only').strip(), b'unrelated')

    def test_preserves_local_changes_and_new_file_collisions(self):
        new = self.root / 'new'
        new.write_text('my file')
        with self.assertRaisesRegex(ValueError, 'local changes'):
            compat.operate('apply', self.root)
        self.assertEqual(new.read_text(), 'my file')
        new.unlink()
        bundled = self.root / 'hermes_cli/tui_dist/entry.js'
        bundled.parent.mkdir(parents=True)
        bundled.touch()
        with self.assertRaisesRegex(ValueError, 'bundled TUI'):
            compat.operate('apply', self.root)
        with patch.dict(os.environ, {'HERMES_TUI_DIR': str(self.root / 'ui-tui')}):
            compat.operate('apply', self.root)
        self.source.write_text('my edits')
        with self.assertRaisesRegex(ValueError, 'local changes'):
            compat.operate('remove', self.root)
        self.git('add', 'existing')
        with self.assertRaisesRegex(ValueError, 'staged'):
            compat.operate('remove', self.root)
        self.assertEqual(self.source.read_text(), 'my edits')

    def test_preflight_preserves_stock_checkout(self):
        with patch.dict(os.environ, {'HERMES_TUI_DIR': 'other'}), self.assertRaisesRegex(ValueError, 'prebuilt'):
            compat.operate('apply', self.root)
        self.dependency.unlink()
        with self.assertRaisesRegex(ValueError, 'node-deps.mjs'):
            compat.operate('apply', self.root)
        self.dependency.touch()
        with patch.dict(compat.RELEASES, {'0' * 40: 'fixture'}, clear=True):
            for action in ('apply', 'check'):
                with self.assertRaisesRegex(ValueError, 'Unsupported Hermes commit') as error:
                    compat.operate(action, self.root)
                for hint in ('Supported builds: fixture', 'enabled in the active Hermes profile',
                             'CLI and TUI get no', 'docs/v3/HERMES.md'):
                    self.assertIn(hint, str(error.exception))
        asset = compat.ASSETS / 'hermes-agent-fixture.patch'
        asset.write_bytes(asset.read_bytes() + b'unexpected content')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            compat.operate('apply', self.root)
        self.assertEqual(self.source.read_text(), 'stock\n')


class HermesCompatPackageTest(unittest.TestCase):
    def test_clean_zip_install_matches_helper_catalog(self):
        source = ROOT / 'template/.claude/hermes-compat'
        helper_path = Path('.claude/scripts/beyin_v3_hermes_compat.py')
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = isolated_env(work / 'home')
        archive = build_package(work / 'release.zip', '3.99.0', env)
        with zipfile.ZipFile(archive) as release:
            # Released updaters validate the old member allowlist before loading the installer.
            self.assertFalse(any('hermes-compat/' in name for name in release.namelist()))
            release.extractall(work / 'release')
        installer = work / 'release/scripts/install_v3.py'
        vault = work / 'vault'
        vault.mkdir()
        done = run_here(installer, ['--vault', vault, '--state', work / 'state'], work, env)
        self.assertEqual(done.returncode, 0, done.stderr)
        catalog = runpy.run_path(str(vault / helper_path))
        assets = vault / '.claude/hermes-compat'
        versions = set(catalog['RELEASES'].values())
        self.assertTrue(versions)
        self.assertEqual(versions, set(catalog['DIGESTS']))
        self.assertEqual({p.name for p in assets.iterdir()},
                         {'LICENSE', *(f'hermes-agent-{v}.patch' for v in versions)})
        self.assertEqual((assets / 'LICENSE').read_bytes(), (source / 'LICENSE').read_bytes())
        for version in versions:
            with self.subTest(version=version):
                filename = f'hermes-agent-{version}.patch'
                data = (assets / filename).read_bytes()
                self.assertEqual(data, (source / filename).read_bytes())
                self.assertEqual(hashlib.sha256(data).hexdigest(), catalog['DIGESTS'][version])
                sections = sum(line.startswith(b'diff --git ') for line in data.splitlines())
                self.assertEqual(len(catalog['patch_files'](data)), sections)

        excluded = work / 'excluded'
        excluded.mkdir()
        done = run_here(installer, ['--vault', excluded, '--state', work / 'excluded-state',
                                    '--exclude-component', 'adapters/hermes'], work, env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse((excluded / '.claude/hermes-compat').exists())
        self.assertFalse((excluded / helper_path).exists())


class HermesCompatStdioUtf8Test(unittest.TestCase):
    def test_cp1252_pipe_preserves_turkish_checkout_path_in_stderr(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = dict(isolated_env(root / 'home'), PYTHONIOENCODING='cp1252', PYTHONUTF8='0')
        checkout = root / 'hermes-Şule'
        checkout.mkdir()
        code = """import sys
from unittest.mock import patch
import beyin_v3_hermes_compat as compat
with patch.object(compat, 'operate', side_effect=ValueError(sys.argv[-1])):
    raise SystemExit(compat.main())
"""
        done = subprocess.run([sys.executable, '-c', code, 'apply', '--checkout', str(checkout)],
                              env=env, cwd=COMPAT_SCRIPT.parent, capture_output=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn('hermes-Şule', done.stderr.decode('utf-8'))


ADAPTER = r'''
import json, sys
from pathlib import Path
data = sys.stdin.buffer.read()
log = Path(sys.argv[1])
with log.open('ab') as handle:
    handle.write(data + b'\n')
print(json.dumps({"hookSpecificOutput": {"additionalContext": "kasa"}}))
'''

BROKEN_OUTPUT = r'''
import sys
sys.stdin.buffer.read()
sys.stdout.buffer.write(b'{"hookSpecificOutput": {"additionalContext": "\xff"}}')
'''


class HermesHookSurrogateTest(HermesCase):
    CHAT = 'webhook'

    def setUp(self):
        super().setUp()
        self.log = self.root / 'stdin.log'
        self.use_adapter(ADAPTER)

    def use_adapter(self, body):
        script = self.root / 'adapter.py'
        script.write_text(body, encoding='utf-8')
        self.enterContext(patch.object(self.module, 'hook_command', return_value=[sys.executable, str(script), str(self.log)]))

    def received(self):
        return [json.loads(line.decode('utf-8')) for line in self.log.read_bytes().splitlines()]

    def test_prompt_bytes_reach_the_adapter(self):
        for platform, text, first in ((self.CHAT, 'merhaba \udcff', False), ('cli', '\udcff', True),
                                      (self.CHAT, 'İstanbul ışığı, çiğ köfte 🍋', False)):
            with self.subTest(platform=platform, text=text):
                hooks = (self.hooks(is_viewer_submission=lambda: True, submission_cwd=lambda: str(self.vault))
                         if first else self.hooks())
                result = hooks['pre_llm_call'](session_id='s', user_message=text, is_first_turn=first, platform=platform)
                self.assertEqual(result, {'context': 'kasa'})
                payload = self.received()[-1]
                self.assertEqual(payload['prompt'], text)
                self.assertEqual(payload['hook_event_name'], 'SessionStart' if first else 'UserPromptSubmit')
                self.assertIn(text.encode('utf-8', 'backslashreplace'), self.log.read_bytes())

    def test_finalize_with_surrogate_escaped_cwd_does_not_raise(self):
        hooks = self.hooks()
        hooks['pre_llm_call'](session_id='sess-3', turn_id='t', user_message='selam',
                              is_first_turn=True, platform='mattermost')
        directory = str(self.vault / 'klas\udcf6r')
        self.assertIsNone(hooks['on_session_finalize'](session_id='sess-3', platform='gateway', cwd=directory))
        end = [p for p in self.received() if p['hook_event_name'] == 'SessionEnd']
        self.assertEqual([p['cwd'] for p in end], [directory])

    def test_undecodable_adapter_output_is_a_logged_transport_failure(self):
        self.use_adapter(BROKEN_OUTPUT)
        hooks = self.hooks()
        with self.assertLogs(self.module.LOGGER, level='WARNING') as logs:
            result = hooks['pre_llm_call'](session_id='sess-5', turn_id='t', user_message='selam',
                                           is_first_turn=False, platform=self.CHAT)
        self.assertIsNone(result)
        self.assertEqual(len(logs.output), 1, logs.output)
        self.assertIn('transport failed', logs.output[0])
        self.assertNotIn('\\xff', logs.output[0], 'Raw child output must not be logged')


def _turn_key(session):
    return hashlib.sha256(session.encode('utf-8')).hexdigest()


class HermesTurnStateTest(HermesCase):
    def setUp(self):
        super().setUp()
        self.file = self.state / self.module.TURNS_FILE
        self.run = self.enterContext(patch.object(self.module, 'run_hook', return_value='ctx'))

    def seed(self, session='synthetic-session', turns=14, platform='cli', at=None):
        self.file.write_text(json.dumps({'schema': 2, 'sessions': {
            _turn_key(session): {'turns': turns, 'platform': platform, 'at': time.time() if at is None else at}
        }}), encoding='utf-8')

    def turn(self, hooks, session='synthetic-session', **kw):
        kw.setdefault('platform', 'mattermost')
        return hooks['pre_llm_call'](session_id=session, user_message='synthetic prompt', **kw)

    def reminders(self, hooks, first, count):
        return [i for i in range(first, first + count) if '[Hafıza]' in self.turn(hooks)['context']]

    def stored(self):
        return json.loads(self.file.read_text(encoding='utf-8'))['sessions']

    def test_failed_replace_does_not_repeat_turn_15_and_recovers_pending_delta(self):
        self.seed()
        original = self.file.read_bytes()
        hooks = self.hooks()
        with patch.object(self.module.os, 'replace', side_effect=PermissionError('synthetic private path')), \
                self.assertLogs(self.module.LOGGER, level='WARNING') as logs:
            self.assertEqual(self.reminders(hooks, 15, 17), [15, 30])
        self.assertEqual(self.file.read_bytes(), original)
        self.assertNotIn('synthetic private path', '\n'.join(logs.output))
        self.turn(self.hooks())
        self.turn(hooks)
        self.assertEqual(self.stored()[_turn_key('synthetic-session')]['turns'], 33)

    def test_session_ids_are_stored_as_hashes_only(self):
        session = 'synthetic-private-chat-id-987654'
        self.seed(session=session)
        result = self.turn(self.hooks(), session)
        self.assertIn('15. mesaj', result['context'])
        data = json.loads(self.file.read_text(encoding='utf-8'))
        self.assertEqual(data['schema'], 2)
        self.assertEqual(data['sessions'][_turn_key(session)]['turns'], 15)
        for path in self.state.iterdir():
            if path.is_file():
                self.assertNotIn(session.encode(), path.read_bytes())
                self.assertNotIn(b'synthetic prompt', path.read_bytes())

    def test_unreadable_or_malformed_file_is_preserved_while_memory_advances(self):
        self.seed()
        hooks = self.hooks()
        self.turn(hooks)
        original = self.file.read_bytes()
        with patch.object(self.module, 'load_turns', side_effect=PermissionError()), self.assertLogs(self.module.LOGGER):
            self.assertEqual(self.reminders(hooks, 16, 15), [30])
        self.assertEqual(self.file.read_bytes(), original)
        self.turn(hooks)
        self.assertEqual(self.stored()[_turn_key('synthetic-session')]['turns'], 31)
        self.file.write_bytes(b'{synthetic malformed')
        with self.assertLogs(self.module.LOGGER):
            self.assertEqual(self.reminders(self.hooks(), 1, 30), [15, 30])
        self.assertEqual(self.file.read_bytes(), b'{synthetic malformed')

    def test_expired_state_is_not_resumed_and_cache_cannot_resurrect_finalized_state(self):
        self.seed(at=time.time() - self.module.TURNS_KEEP_SECONDS - 1)
        one = self.hooks()
        self.assertNotIn('[Hafıza]', self.turn(one)['context'])
        self.assertEqual(self.stored()[_turn_key('synthetic-session')]['turns'], 1)
        two = self.hooks()
        two['on_session_finalize'](session_id='synthetic-session')
        self.turn(one)
        self.assertEqual(self.stored()[_turn_key('synthetic-session')]['turns'], 1)

    def test_successful_finalize_does_not_override_another_process_reopening_session(self):
        self.seed()
        one = self.hooks()
        one['on_session_finalize'](session_id='synthetic-session')
        two = self.hooks()
        self.turn(two, is_first_turn=True, platform='telegram')
        self.turn(one)
        self.assertEqual(self.stored()[_turn_key('synthetic-session')]['turns'], 2)
        self.assertEqual(self.stored()[_turn_key('synthetic-session')]['platform'], 'telegram')

    @unittest.skipIf(os.name == 'nt', 'POSIX permission fixture')
    def test_real_permission_errors_preserve_state_and_cadence(self):
        for path, mode, access, restore in [(self.state, 0o500, os.W_OK, 0o700), (self.file, 0, os.R_OK, 0o600)]:
            with self.subTest(path=path):
                self.seed()
                hooks = self.hooks()
                if path == self.file:
                    self.turn(hooks)
                original = self.file.read_bytes()
                path.chmod(mode)
                try:
                    if os.access(path, access):
                        self.skipTest('executor bypasses POSIX permissions')
                    with self.assertLogs(self.module.LOGGER):
                        if path == self.file:
                            self.assertEqual(self.reminders(hooks, 16, 15), [30])
                        else:
                            self.assertEqual(self.reminders(hooks, 15, 2), [15])
                finally:
                    path.chmod(restore)
                self.assertEqual(self.file.read_bytes(), original)
                self.turn(hooks)
                self.assertEqual(self.stored()[_turn_key('synthetic-session')]['turns'], 31 if path == self.file else 17)

    def test_failed_finalize_discards_unwritten_delta_even_when_disk_stays_unreadable(self):
        self.seed(platform='telegram')
        hooks = self.hooks()
        with patch.object(self.module.os, 'replace', side_effect=PermissionError()), \
                self.assertLogs(self.module.LOGGER, level='WARNING'):
            self.turn(hooks)
            hooks['on_session_finalize'](session_id='synthetic-session', platform='gateway')
        self.assertEqual([call.args[2]['hook_event_name'] for call in self.run.call_args_list], ['UserPromptSubmit'])
        with patch.object(self.module, 'load_turns', side_effect=PermissionError()), \
                self.assertLogs(self.module.LOGGER, level='WARNING'):
            self.turn(hooks, is_first_turn=True, platform='mattermost')
        self.turn(hooks)
        self.assertEqual(self.stored()[_turn_key('synthetic-session')]['turns'], 2)

    def test_repeated_failed_finalize_keeps_known_unattended_platform(self):
        self.seed(platform='telegram')
        hooks = self.hooks()
        with patch.object(self.module.os, 'replace', side_effect=PermissionError()), \
                self.assertLogs(self.module.LOGGER, level='WARNING'):
            for _ in range(2):
                hooks['on_session_finalize'](session_id='synthetic-session', platform='gateway')
        hooks['on_session_finalize'](session_id='synthetic-session', platform='gateway')
        self.run.assert_not_called()
        self.assertNotIn(_turn_key('synthetic-session'), self.stored())

    def test_failed_finalize_does_not_override_newer_disk_platform_on_recovery(self):
        self.seed(platform='cli')
        one = self.hooks()
        with patch.object(self.module.os, 'replace', side_effect=PermissionError()), \
                self.assertLogs(self.module.LOGGER, level='WARNING'):
            one['on_session_finalize'](session_id='synthetic-session')
            self.turn(one, is_first_turn=True, platform='mattermost')
        two = self.hooks()
        self.turn(two, is_first_turn=True, platform='telegram')
        self.turn(one)
        self.assertEqual(self.stored()[_turn_key('synthetic-session')]['platform'], 'telegram')
        self.assertEqual(self.stored()[_turn_key('synthetic-session')]['turns'], 17)

    def test_retention_bounds_include_dirty_memory_and_reject_nonfinite_times(self):
        records = {_turn_key('synthetic-' + str(i)): {'turns': 14, 'platform': 'telegram', 'at': time.time() - i}
                   for i in range(self.module.TURNS_KEEP_MAX + 10)}
        for value in ('nan', 'inf'):
            records[_turn_key(value)] = dict(turns=14, platform='cli', at=float(value))
        self.file.write_text(json.dumps({'schema': 2, 'sessions': records}), encoding='utf-8')
        hooks = self.hooks()
        self.turn(hooks)
        self.assertEqual(len(self.stored()), self.module.TURNS_KEEP_MAX)
        self.assertTrue(self.stored().keys().isdisjoint(map(_turn_key, ('synthetic-209', 'nan', 'inf'))))
        with patch.object(self.module.time, 'time', return_value=time.time()), \
                patch.object(self.module, 'load_turns', side_effect=PermissionError()), \
                self.assertLogs(self.module.LOGGER, level='WARNING'):
            for i in range(self.module.TURNS_KEEP_MAX + 1):
                self.turn(hooks, 'synthetic-dirty-' + str(i), is_first_turn=True, platform='mattermost')
            self.turn(hooks, 'synthetic-dirty-0')
        self.turn(hooks, 'synthetic-dirty-0')
        self.assertEqual(self.stored()[_turn_key('synthetic-dirty-0')]['turns'], 2)

    def test_same_tick_persistence_keeps_most_recent_touches_across_restart(self):
        with patch.object(self.module.time, 'time', return_value=time.time()), \
                patch.object(self.module, 'TURNS_KEEP_MAX', 2):
            hooks = self.hooks()
            for session in ('synthetic-first', 'synthetic-second', 'synthetic-first'):
                self.turn(hooks, session)
            self.turn(self.hooks(), 'synthetic-third')
        records = self.stored()
        self.assertEqual(set(records), {_turn_key('synthetic-first'), _turn_key('synthetic-third')})
        self.assertEqual(records[_turn_key('synthetic-first')]['turns'], 2)
        self.assertEqual(records[_turn_key('synthetic-third')]['turns'], 1)

    def test_same_tick_cwd_cache_keeps_most_recent_touches(self):
        with patch.object(self.module.time, 'time', return_value=time.time()), \
                patch.object(self.module, 'TURNS_KEEP_MAX', 2):
            hooks = self.hooks()
            for session in ('synthetic-first', 'synthetic-second', 'synthetic-first', 'synthetic-third'):
                self.turn(hooks, session, cwd=str(self.vault / session))
            calls = self.run.call_count
            hooks['on_session_finalize'](session_id='synthetic-second')
            self.assertEqual(self.run.call_count, calls, 'an evicted session has no admitted evidence left')
            for session in ('synthetic-first', 'synthetic-third'):
                hooks['on_session_finalize'](session_id=session)
                self.assertEqual(self.run.call_args.args[2]['cwd'], str(self.vault / session))

    def test_first_turn_without_platform_does_not_forget_known_unattended_platform(self):
        self.seed(platform='telegram')
        original = self.file.read_bytes()
        hooks = self.hooks()
        self.assertIsNone(self.turn(hooks, is_first_turn=True, platform=None), 'no platform, no admission')
        self.assertEqual(self.file.read_bytes(), original, 'a refused turn leaves the stored platform alone')
        hooks['on_session_finalize'](session_id='synthetic-session', platform='gateway')
        self.run.assert_not_called()

    def test_malformed_numeric_time_and_surrogate_id_fail_open(self):
        self.seed(session='synthetic-invalid-time', at=10 ** 400)
        hooks = self.hooks()
        self.turn(hooks, 'synthetic-\ud800')
        self.assertEqual(len(self.stored()), 1)
        self.assertEqual(next(iter(self.stored().values()))['turns'], 1)
        self.turn(hooks, 'synthetic-\ud801')
        self.assertEqual(sorted(r['turns'] for r in self.stored().values()), [1, 1])

    @unittest.skipIf(os.name == 'nt', 'POSIX unlock injection; close releases the real lock')
    def test_unlock_error_after_commit_does_not_replay_committed_increment(self):
        import fcntl
        self.seed()
        hooks = self.hooks()
        flock = fcntl.flock
        def failing_unlock(fd, operation):
            if operation == fcntl.LOCK_UN:
                raise OSError('synthetic unlock error')
            return flock(fd, operation)
        with patch.object(fcntl, 'flock', failing_unlock), self.assertLogs(self.module.LOGGER, level='WARNING'):
            self.turn(hooks)
        self.turn(hooks)
        self.assertEqual(self.stored()[_turn_key('synthetic-session')]['turns'], 16)

    def worker(self, code, *args):
        prelude = 'import sys,time\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nimport beyin_v3_hermes as m\n'
        process = subprocess.Popen([sys.executable, '-c', prelude + code, str(MODULE.parent), *args],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding='utf-8', env=inherited_env())
        def stop():
            if process.poll() is None:
                process.kill()
                process.communicate()
        self.addCleanup(stop)
        self.assertEqual(process.stdout.readline().strip(), 'ready')
        return process

    def test_lock_timeout_is_bounded_and_deferred_turns_reconcile(self):
        self.seed()
        original = self.file.read_bytes()
        worker = self.worker('''with m._turns_lock(sys.argv[2]):
    print("ready", flush=True)
    sys.stdin.readline()
''', self.state)
        hooks = self.hooks()
        start = time.monotonic()
        with patch.object(self.module, 'TURNS_LOCK_TIMEOUT', .05), self.assertLogs(self.module.LOGGER):
            self.assertEqual(self.reminders(hooks, 15, 2), [15])
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(self.file.read_bytes(), original)
        _, stderr = worker.communicate('release\n', timeout=10)
        self.assertEqual(worker.returncode, 0, stderr)
        self.turn(hooks)
        self.assertEqual(self.stored()[_turn_key('synthetic-session')]['turns'], 17)

    def test_competing_processes_keep_all_sessions_and_all_shared_turns(self):
        code = '''m.run_hook = lambda *a, **kw: ''
m.TURNS_LOCK_TIMEOUT=20
original=m.load_turns
def delayed(*a,**kw):
    value=original(*a,**kw);time.sleep(.015);return value
m.load_turns=delayed
hooks=m.make_hooks(Path(sys.argv[2]),Path(sys.argv[3]))
print("ready",flush=True);sys.stdin.readline()
for n in range(5):
    for session in ("synthetic-shared", "synthetic-worker-"+sys.argv[4]):
        hooks["pre_llm_call"](session_id=session,platform="telegram",is_first_turn=n==0)
'''
        workers = [self.worker(code, self.vault, self.state, str(i)) for i in range(4)]
        for worker in workers:
            worker.stdin.write('go\n')
            worker.stdin.flush()
        for worker in workers:
            _, stderr = worker.communicate(timeout=30)
            self.assertEqual((worker.returncode, stderr), (0, ''))
        records = self.stored()
        self.assertEqual(len(records), 5)
        self.assertEqual(records[_turn_key('synthetic-shared')]['turns'], 20)
        for i in range(4):
            self.assertEqual(records[_turn_key('synthetic-worker-' + str(i))]['turns'], 5)
        hooks = self.hooks()
        hooks['on_session_finalize'](session_id='synthetic-shared', platform='gateway')
        self.run.assert_not_called()
        self.assertNotIn(_turn_key('synthetic-shared'), self.stored())


class HermesVaultTildeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.home = self.root / 'home'
        self.cwd = self.root / 'workdir'
        self.vault = self.home / 'Beyin Vault'
        self.state = self.home / 'state'
        for folder in (self.home, self.cwd, self.vault, self.state):
            folder.mkdir(parents=True)
        (self.vault / '.beyin-runtime.json').write_text(
            json.dumps({'state': str(self.state)}), encoding='utf-8'
        )
        scripts_dir = self.vault / '.claude/scripts'
        scripts_dir.mkdir(parents=True)
        shutil.copy2(MODULE, scripts_dir / 'beyin_v3_hermes.py')
        shutil.copy2(SCRIPTS / 'beyin_v3_files.py', scripts_dir / 'beyin_v3_files.py')
        self.env = isolated_env(self.home)
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.hermes = load(MODULE, 'test_hermes_tilde_module')

    def register(self, vault):
        shim_path = self.root / 'shim_init.py'
        shim_path.write_bytes(self.hermes.plan_plugin(self.root / 'baska', self.state)['.claude/hermes-plugin/__init__.py'])
        ctx = FakeHermesContext()
        with chdir(self.cwd), patch.dict(os.environ, {'BEYIN_VAULT': vault}):
            load(shim_path, 'test_hermes_shim').register(ctx)
        self.assertFalse((self.cwd / '~').exists())
        return set(ctx.hooks)

    def test_plugin_shim_expands_tilde_vault(self):
        self.assertEqual(self.register('~/Beyin Vault'), {'pre_llm_call', 'on_session_finalize'})
        self.assertEqual(self.register(str(self.vault)), {'pre_llm_call', 'on_session_finalize'})
        self.assertTrue((self.state / self.hermes.LOCAL_CONTEXT_FILE).is_file())

    def test_missing_tilde_vault_stays_silent(self):
        self.assertEqual(self.register('~/olmayan-kasa'), set())


if __name__ == '__main__':
    unittest.main()
