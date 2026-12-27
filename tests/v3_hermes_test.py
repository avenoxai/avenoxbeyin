"""Hermes harness contract: same adapter, same context, real plugin hook shapes."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from contextlib import chdir
import time
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import (ROOT, ScratchDirectory, isolated_env, patient_install, run_installer, run_python)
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
        result = run_installer(self.vault, self.state, self.env)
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
        run_python(self.vault / '.claude/scripts/beyin_v3_hook.py', args, self.vault, self.env).check_returncode()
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

if __name__ == '__main__':
    unittest.main()
