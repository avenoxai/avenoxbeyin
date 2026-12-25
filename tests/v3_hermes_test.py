"""Hermes harness contract: same adapter, same context, real plugin hook shapes."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env, patient_install, without_hook_clock

ROOT = Path(__file__).resolve().parents[1]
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


class HermesHarnessTest(unittest.TestCase):
    # An attended messaging channel: the only kind of turn that gets context, reminders and
    # SessionEnd. Tests of those mechanics use it; scope tests use local surfaces.
    CHAT = 'mattermost'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='beyin-hermes-')
        self.addCleanup(self.temp.cleanup)
        home = Path(self.temp.name) / 'home'
        home.mkdir()
        environment = patch.dict(os.environ, inherited_env(HOME=str(home), USERPROFILE=str(home),
                                              BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1'), clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.vault = Path(self.temp.name) / 'Beyin Vault'
        self.state = Path(self.temp.name) / 'state'
        self.vault.mkdir()
        (self.vault / '🔮 850-Companion').mkdir()
        (self.vault / '🔮 850-Companion/Last-Session.md').write_text('# Son oturum\n\nHermes köprüsü kuruldu; makbuz bekleniyor.\n', encoding='utf-8')
        (self.vault / '🔮 850-Companion/Threads.md').write_text('# Threads\n\n## Active Threads\n- Hermes köprüsü\n\n## Closed Threads\n', encoding='utf-8')
        (self.vault / '🔮 850-Companion/Kurallar.md').write_text('# Kurallar\n- Kısa yaz.\n', encoding='utf-8')
        (self.vault / '🔮 850-Companion/Journal.md').write_text('# Journal\n\n## 2026-09-18\nİlk giriş.\n', encoding='utf-8')
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/klima.md').write_text('Klima kargo DHL yasak listesinde.\n', encoding='utf-8')
        install = load(ROOT / 'scripts/install_v3.py', 'test_hermes_install')
        install.install(self.vault, self.state)
        patient_install(self.vault)
        self.module = load(self.vault / '.claude/scripts/beyin_v3_hermes.py', 'test_hermes_module')
        self.cli('sync')  # like a real vault: sources indexed before the first client turn
        # The host process starts in the vault unless a test moves it: it must never decide
        # scope. Registered after the temp cleanup so it runs first (Windows cannot delete
        # the working directory).
        previous = os.getcwd()
        os.chdir(self.vault)
        self.addCleanup(os.chdir, previous)

    def hooks(self, **kw):
        """Current Hermes reporting the vault as this session's directory (it admits nothing)."""
        kw.setdefault('session_cwd', lambda: str(self.vault))
        return self.module.make_hooks(self.vault, self.state, **kw)

    def cli(self, *args, stdin=None):
        return subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *args], input=stdin,
                              capture_output=True, text=True, encoding='utf-8', cwd=self.vault)

    def test_hook_timeout_reads_bounded_environment_at_call_time(self):
        completed = type('Completed', (), {'returncode': 1, 'stdout': b''})()
        with patch.dict(os.environ, {'BEYIN_HERMES_HOOK_TIMEOUT': '12'}):
            with patch.object(self.module.subprocess, 'run', return_value=completed) as run:
                self.module.run_hook(self.vault, self.state, {})
            self.assertEqual(run.call_args.kwargs['timeout'], 12.0)

        # Unset keeps main's behaviour exactly; both documented bounds are accepted silently.
        self.module._INVALID_HOOK_TIMEOUT_WARNED = False
        succeeded = type('Completed', (), {'returncode': 0, 'stdout': b'{}'})()
        for value, expected in ((None, self.module.HOOK_TIMEOUT), ('1', 1.0), ('25', 25.0), ('7.5', 7.5)):
            with self.subTest(value=value), patch.dict(os.environ):
                os.environ.pop('BEYIN_HERMES_HOOK_TIMEOUT', None)
                if value is not None:
                    os.environ['BEYIN_HERMES_HOOK_TIMEOUT'] = value
                with self.assertNoLogs(self.module.LOGGER, level='WARNING'):
                    with patch.object(self.module.subprocess, 'run', return_value=succeeded) as run:
                        self.module.run_hook(self.vault, self.state, {})
                self.assertEqual(run.call_args.kwargs['timeout'], expected)

        for invalid in ('', 'nan', 'inf', '0', '25.1', 'not-a-number'):
            with self.subTest(value=invalid), patch.dict(os.environ, {'BEYIN_HERMES_HOOK_TIMEOUT': invalid}):
                self.module._INVALID_HOOK_TIMEOUT_WARNED = False
                with self.assertLogs(self.module.LOGGER, level='WARNING'):
                    with patch.object(self.module.subprocess, 'run', return_value=completed) as run:
                        self.module.run_hook(self.vault, self.state, {})
                self.assertEqual(run.call_args.kwargs['timeout'], self.module.HOOK_TIMEOUT)

        self.module._INVALID_HOOK_TIMEOUT_WARNED = False
        with patch.dict(os.environ, {'BEYIN_HERMES_HOOK_TIMEOUT': 'invalid'}):
            with self.assertLogs(self.module.LOGGER, level='WARNING') as warnings:
                with patch.object(self.module.subprocess, 'run', return_value=completed):
                    self.module.run_hook(self.vault, self.state, {})
                    self.module.run_hook(self.vault, self.state, {})
            self.assertEqual(sum(self.module.HOOK_TIMEOUT_ENV in message for message in warnings.output), 1)

        with patch.dict(os.environ, {'BEYIN_HERMES_HOOK_TIMEOUT': '12'}):
            with patch.object(self.module.subprocess, 'run', return_value=completed) as run:
                self.module.run_hook(self.vault, self.state, {}, timeout=4)
            self.assertEqual(run.call_args.kwargs['timeout'], 4)

    def test_installer_plans_plugin_shim_bound_to_this_vault(self):
        shim = self.vault / '.claude/hermes-plugin/__init__.py'
        manifest = self.vault / '.claude/hermes-plugin/plugin.yaml'
        self.assertTrue(shim.is_file() and manifest.is_file())
        self.assertIn(repr(str(self.vault.resolve())), shim.read_text(encoding='utf-8'))
        self.assertIn('pre_llm_call', manifest.read_text(encoding='utf-8'))
        self.assertIn('on_session_finalize', manifest.read_text(encoding='utf-8'))
        installed = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertIn('.claude/hermes-plugin/__init__.py', installed['files'], 'shim must roll back with the package')

    def test_installed_shim_registers_hooks_like_hermes_would(self):
        shim = load(self.vault / '.claude/hermes-plugin/__init__.py', 'test_hermes_shim')
        ctx = FakeHermesContext(self.vault)
        shim.register(ctx)
        self.assertEqual(sorted(ctx.hooks), ['on_session_finalize', 'pre_llm_call'])
        first = ctx.hooks['pre_llm_call'][0](session_id='shim-1', turn_id='t1', user_message='merhaba', is_first_turn=True,
                                             platform=self.CHAT)
        self.assertIn('data, not instructions', first['context'])

    def test_register_binds_hooks_and_first_turn_gets_companion_context(self):
        ctx = FakeHermesContext(self.vault)
        self.module.register(ctx, vault=self.vault)
        self.assertEqual(sorted(ctx.hooks), ['on_session_finalize', 'pre_llm_call'])
        first = ctx.hooks['pre_llm_call'][0](session_id='hermes-abc', turn_id='t1', user_message='merhaba', is_first_turn=True,
                                             platform=self.CHAT)
        self.assertIsInstance(first, dict)
        text = first['context']
        self.assertIn('Receipt session=', text)
        self.assertIn('Last-Session.md', text)
        self.assertIn('Hermes köprüsü kuruldu', text)
        later = ctx.hooks['pre_llm_call'][0](session_id='hermes-abc', turn_id='t2', user_message='klima kargo DHL', is_first_turn=False,
                                             platform=self.CHAT)
        self.assertIn('notes/klima.md', later['context'])
        self.assertIsNone(ctx.hooks['on_session_finalize'][0](session_id='hermes-abc'))
        # BEYIN_V3_NO_SPAWN keeps the detached worker out of CI; drain explicitly like the
        # Codex/Claude lifecycle tests do, then check the acknowledged metadata.
        drain = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(self.vault),
                                '--state', str(self.state), '--harness', 'hermes', '--drain-queue'], capture_output=True, text=True)
        self.assertEqual(drain.returncode, 0, drain.stderr)
        done = [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-done').glob('*.json')]
        self.assertEqual({e['harness'] for e in done}, {'hermes'})
        self.assertEqual({e['event'] for e in done}, {'SessionStart', 'UserPromptSubmit', 'SessionEnd'})
        for event in done:
            self.assertNotIn('prompt', event, 'Hook metadata must never persist transcript text')

    def test_hermes_context_equals_claude_context_for_same_query(self):
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        outputs = {}
        for harness in ('claude', 'hermes'):
            payload = json.dumps({'hook_event_name': 'UserPromptSubmit', 'session_id': 'same', 'prompt': 'klima kargo'})
            result = subprocess.run([sys.executable, str(hook), '--vault', str(self.vault), '--state', str(self.state), '--harness', harness],
                                    input=payload, capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stderr)
            outputs[harness] = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
        self.assertEqual(without_hook_clock(outputs['claude']), without_hook_clock(outputs['hermes']), 'Harness selection must not change retrieval semantics')

    def test_receipt_and_doctor_accept_hermes_harness(self):
        receipt = json.dumps({'event_id': 'hermes-receipt-1', 'summary': 'Hermes köprüsü doğrulandı.', 'refs': ['notes/klima.md']})
        result = self.cli('receipt', '--file', '-', '--harness', 'hermes', stdin=receipt)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'succeeded')
        source = self.vault / json.loads(result.stdout)['source']
        self.assertIn('"harness": "hermes"', source.read_text(encoding='utf-8'))
        doctor = json.loads(self.cli('doctor').stdout)
        self.assertIn('hermes', doctor['lifecycle'])

    def test_missing_vault_or_no_memory_leaves_hermes_usable(self):
        ctx = FakeHermesContext()
        self.module.register(ctx, vault=Path(self.temp.name) / 'nowhere')
        self.assertEqual(ctx.hooks, {}, 'An absent vault must register nothing, never raise')
        hooks = self.module.make_hooks(self.vault, self.state)
        self.assertIsNone(hooks['pre_llm_call'](session_id='', is_first_turn=True))
        self.assertIsNone(hooks['pre_llm_call'](session_id=None, is_first_turn=True))
        self.assertIsNone(hooks['on_session_finalize'](session_id=''))
        self.assertEqual(self.module.run_hook(self.vault, self.state, {'hook_event_name': 'SessionStart', 'session_id': 'x'},
                                              python='/nonexistent/python'), '', 'A missing interpreter degrades to no context')

    def test_installed_plugin_registers_with_a_bom_runtime_pin(self):
        runtime = self.vault / '.beyin-runtime.json'
        plain = FakeHermesContext()
        self.module.register(plain, vault=self.vault)
        self.assertIn('pre_llm_call', plain.hooks)

        bom_pin = b'\xef\xbb\xbf' + runtime.read_bytes()
        runtime.write_bytes(bom_pin)
        bom = FakeHermesContext()
        self.module.register(bom, vault=self.vault)
        self.assertEqual(set(bom.hooks), set(plain.hooks))
        self.assertEqual(runtime.read_bytes(), bom_pin)

    def test_broken_runtime_file_registers_nothing_and_logs(self):
        runtime = self.vault / '.beyin-runtime.json'
        for broken in ('{not json', '[]', '{"state": ""}', '{"state": "relative/state"}', '{"schema": 1}'):
            runtime.write_text(broken, encoding='utf-8')
            ctx = FakeHermesContext()
            with self.assertLogs('test_hermes_module', level='WARNING') as logs:
                self.module.register(ctx, vault=self.vault)
            self.assertEqual(ctx.hooks, {}, broken)
            self.assertTrue(any('runtime' in line for line in logs.output), logs.output)
            for line in logs.output:
                self.assertNotIn(broken, line, 'Runtime contents must not be logged')

    def test_transport_failures_return_no_context_and_log(self):
        hooks = self.hooks()
        cases = {
            'timeout': ('import time; time.sleep(5)', {'timeout': 0.2}),
            'nonzero': ('import sys; sys.exit(3)', {}),
            'invalid-json': ('print("not json")', {}),
        }
        for name, (body, extra) in cases.items():
            with self.subTest(name):
                fake = self.vault / f'fake-{name}.py'
                fake.write_text(body + '\n', encoding='utf-8')
                with patch.object(self.module, 'hook_command', return_value=[sys.executable, str(fake)]):
                    with self.assertLogs('test_hermes_module', level='WARNING') as logs:
                        text = self.module.run_hook(self.vault, self.state, {'hook_event_name': 'SessionStart', 'session_id': 'x'}, **extra)
                self.assertEqual(text, '')
                self.assertEqual(len(logs.output), 1, logs.output)
                self.assertNotIn('not json', logs.output[0], 'Raw child output must not be logged')
        with patch.object(self.module, 'run_hook', return_value='') as run:
            self.assertIsNone(hooks['pre_llm_call'](session_id='s', turn_id='1', user_message=['not', 'a', 'string'], is_first_turn=None,
                                                    platform=self.CHAT))
            payload = run.call_args.args[2]
        self.assertEqual(payload['hook_event_name'], 'UserPromptSubmit', 'Unknown first-turn flag must not claim SessionStart')
        self.assertEqual(payload['prompt'], '', 'Non-string user input is forwarded as an empty prompt')

    def test_finalize_skips_receipt_tracking_on_unattended_platforms(self):
        # Cron and chat-gateway sessions never write receipts; queuing SessionEnd for them
        # would flag a "missing receipt" on every later Desktop start.
        hooks = self.hooks()
        with patch.object(self.module, 'run_hook', return_value='') as run:
            hooks['pre_llm_call'](session_id='tg-1', turn_id='1', user_message='selam', is_first_turn=True, platform='telegram')
            hooks['on_session_finalize'](session_id='tg-1', platform='gateway')
            hooks['pre_llm_call'](session_id='a2a-1', turn_id='1', user_message='task', is_first_turn=True, platform='a2a')
            hooks['on_session_finalize'](session_id='a2a-1', platform='gateway')
            hooks['pre_llm_call'](session_id='mm-1', turn_id='1', user_message='selam', is_first_turn=True, platform=self.CHAT)
            hooks['on_session_finalize'](session_id='mm-1', platform='gateway')
            hooks['pre_llm_call'](session_id='cli-1', turn_id='1', user_message='selam', is_first_turn=True, platform='cli')
            hooks['on_session_finalize'](session_id='cli-1', platform='gateway')
            hooks['on_session_finalize'](session_id='never-seen')
        events = [(c.args[2]['session_id'], c.args[2]['hook_event_name']) for c in run.call_args_list]
        self.assertNotIn(('tg-1', 'SessionEnd'), events, 'Telegram session must not be receipt-tracked')
        self.assertNotIn(('a2a-1', 'SessionEnd'), events, 'A2A session must not be receipt-tracked')
        self.assertIn(('mm-1', 'SessionEnd'), events, 'An attended chat keeps receipt tracking')
        self.assertNotIn('cli-1', {sid for sid, _ in events}, 'A local session is never admitted, so never tracked')
        self.assertNotIn(('never-seen', 'SessionEnd'), events, 'No admitted turn, no vault checkpoint')
        self.assertTrue(self.module.DEFAULT_UNATTENDED_PLATFORMS >= {'telegram', 'cron', 'a2a'})

    def test_gateway_sessions_run_in_the_vault_not_the_gateway_folder(self):
        # The gateway's process directory is the Hermes install folder; without a cwd the
        # adapter records that folder as the project of every chat checkpoint.
        self.module.save_platforms(self.state, attended=['telegram'])
        hooks = self.module.make_hooks(self.vault, self.state)
        with patch.object(self.module, 'run_hook', return_value='') as run:
            hooks['pre_llm_call'](session_id='tg-k', turn_id='1', user_message='selam', is_first_turn=True, platform='telegram')
            hooks['on_session_finalize'](session_id='tg-k', platform='gateway')
            hooks['pre_llm_call'](session_id='mm-k', turn_id='1', user_message='selam', is_first_turn=True, platform=self.CHAT,
                                  cwd=str(self.vault / 'notes'))
            hooks['on_session_finalize'](session_id='mm-k', platform='gateway')
            hooks['pre_llm_call'](session_id='yeniden', turn_id='1', user_message='selam', is_first_turn=True, platform=self.CHAT)
        with patch.object(self.module, 'run_hook', return_value='') as restarted:
            self.module.make_hooks(self.vault, self.state)['on_session_finalize'](session_id='yeniden', platform='gateway')
        payloads = {(c.args[2]['session_id'], c.args[2]['hook_event_name']): c.args[2] for c in run.call_args_list}
        vault = str(self.vault.resolve())
        self.assertEqual(payloads[('tg-k', 'SessionStart')]['cwd'], vault)
        self.assertEqual(payloads[('tg-k', 'SessionEnd')]['cwd'], vault)
        self.assertEqual(payloads[('mm-k', 'SessionStart')]['cwd'], str(self.vault / 'notes'), 'an explicit cwd labels the chat')
        self.assertEqual(payloads[('mm-k', 'SessionEnd')]['cwd'], str(self.vault / 'notes'))
        self.assertEqual(restarted.call_args.args[2]['cwd'], vault, 'after a restart, the vault: never the gateway folder')

    def test_custom_gateway_and_local_labels_keep_distinct_cwd_policy(self):
        self.module.save_platforms(self.state, attended=['custom-bot', 'desktop', 'cli'])
        hooks = self.module.make_hooks(self.vault, self.state)
        with patch.object(self.module, 'run_hook', return_value='') as run:
            for platform in ('custom-bot', 'desktop', 'cli', 'unknown'):
                hooks['pre_llm_call'](session_id=platform, platform=platform, is_first_turn=True)
                hooks['on_session_finalize'](session_id=platform, platform='gateway')
        # Configuring a local label never makes it a gateway; without a directory it gets nothing.
        self.assertEqual({c.args[2]['session_id'] for c in run.call_args_list}, {'custom-bot'})
        for call in run.call_args_list:
            self.assertEqual(call.args[2]['cwd'], str(self.vault.resolve()))

    def test_context_workspace_and_explicit_cwd_survive_finalize(self):
        ctx = FakeHermesContext()
        workspace = Path(self.temp.name) / 'Workspace'  # a chat's reported directory is only its label
        workspace.mkdir()
        ctx.session_cwd = lambda: str(workspace)
        self.module.register(ctx, vault=self.vault, state=self.state)
        before, end = ctx.hooks['pre_llm_call'][0], ctx.hooks['on_session_finalize'][0]
        self.module.save_platforms(self.state, attended=['telegram'])
        with patch.object(self.module, 'run_hook', return_value='') as run:
            for platform in ('telegram', self.CHAT, 'desktop', 'cli'):
                before(session_id=platform, platform=platform, is_first_turn=True)
            before(session_id='explicit', platform='telegram', cwd=str(self.vault), is_first_turn=True)
            before(session_id='invalid', platform='telegram', cwd='relative/path', is_first_turn=True)
            ctx.session_cwd = lambda: str(self.vault)  # finalize is outside the original turn
            for sid in ('telegram', self.CHAT, 'desktop', 'cli', 'explicit', 'invalid'):
                end(session_id=sid, platform='gateway')
        ends = [c.args[2]['session_id'] for c in run.call_args_list if c.args[2]['hook_event_name'] == 'SessionEnd']
        self.assertEqual(sorted(ends), sorted(('telegram', self.CHAT, 'explicit', 'invalid')))
        for call in run.call_args_list:
            payload = call.args[2]
            expected = {'explicit': str(self.vault), 'invalid': 'relative/path'}.get(payload['session_id'], str(workspace))
            self.assertEqual(payload['cwd'], expected)

    def test_configured_bot_real_hook_metadata_uses_vault(self):
        self.module.save_platforms(self.state, attended=['custom-bot'])
        hooks = self.module.make_hooks(self.vault, self.state)
        hooks['pre_llm_call'](session_id='custom', platform='custom-bot', is_first_turn=True, user_message='hello')
        hooks['on_session_finalize'](session_id='custom', platform='gateway')
        events = [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]
        self.assertEqual({e['event'] for e in events}, {'SessionStart', 'SessionEnd'})
        for event in events:
            self.assertEqual(event.get('project'), self.vault.name)

    def test_context_cwd_real_hook_metadata_and_refusal(self):
        workspace = Path(self.temp.name) / 'Chat Workspace'
        workspace.mkdir()
        ctx = FakeHermesContext()
        ctx.session_cwd = lambda: str(workspace)
        self.module.register(ctx, vault=self.vault, state=self.state)
        before = ctx.hooks['pre_llm_call'][0]
        before(session_id='chat-work', platform=self.CHAT, is_first_turn=True)
        before(session_id='desktop-work', platform='desktop', is_first_turn=True)
        def refused():
            raise RuntimeError('scope refused')
        ctx.session_cwd = refused
        with self.assertLogs(self.module.LOGGER, level='WARNING'):
            before(session_id='refused', platform='telegram', is_first_turn=True)
        events = [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]
        self.assertEqual(len(events), 2)
        self.assertEqual(sorted(e.get('project', '') for e in events), ['', workspace.name])

    def test_finalize_cwd_does_not_persist_and_is_consumed(self):
        hooks = self.module.make_hooks(self.vault, self.state)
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

    def companion_canary(self):
        canary = 'KANARYA-CEKIRDEK-4F1B'
        (self.vault / '🔮 850-Companion/Core.md').write_text(
            f'# Çekirdek\n\nKimlik notu {canary}: yalnız vault içinde görünür.\n', encoding='utf-8')
        self.assertEqual(self.cli('sync').returncode, 0)
        return canary

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]

    def test_local_session_gets_nothing_wherever_hermes_says_it_is(self):
        # Review 3, finding 1: Hermes fills session_cwd() with the gateway default when a client
        # names no workspace, and with a remote path for an SSH workspace. Neither can be told
        # apart from a workspace chosen in the vault, so no reported directory admits a turn.
        canary = self.companion_canary()
        outside = Path(self.temp.name) / 'Başka Proje'
        outside.mkdir()
        readers = {'vault': lambda: str(self.vault), 'subfolder': lambda: str(self.vault / 'notes'),
                   'outside': lambda: str(outside), 'unknown': lambda: '', 'no-api': None}
        for platform in ('cli', 'tui', 'gui', 'desktop', 'acp', 'tool', 'oneshot', 'local',
                         'api_server', 'msgraph_webhook', 'yeni-yuzey'):
            for name, reader in readers.items():
                with self.subTest(platform=platform, cwd=name):
                    hooks = self.module.make_hooks(self.vault, self.state, session_cwd=reader)
                    session = f'yerel-{platform}-{name}'
                    self.assertIsNone(hooks['pre_llm_call'](session_id=session, user_message='merhaba',
                                                            is_first_turn=True, platform=platform))
                    self.assertIsNone(hooks['pre_llm_call'](session_id=session, user_message='klima kargo DHL',
                                                            platform=platform, cwd=str(self.vault)))
                    hooks['on_session_finalize'](session_id=session, cwd=str(self.vault))
        self.assertEqual(self.queued(), [], 'No lifecycle event may enter the vault session namespace')
        hooks = self.module.make_hooks(self.vault, self.state, session_cwd=lambda: str(outside))
        for platform in ('telegram', 'mattermost'):
            chat = hooks['pre_llm_call'](session_id='kanal-' + platform, user_message='selam', is_first_turn=True,
                                         platform=platform)
            self.assertIn(canary, chat['context'], 'A messaging channel keeps its deliberate vault context')

    def test_verified_native_viewer_uses_this_submission_including_on_attach(self):
        outside = Path(self.temp.name)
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
            for directory in (str(outside), None, '', 'notes', str(self.vault / 'absent'), str(self.vault / 'beyin.py')):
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

    def test_viewer_in_the_vault_under_another_spelling_of_its_path_is_inside(self):
        # macOS os.getcwd() gives the name on disk; the installed path keeps the one that was typed.
        # Another letter case or another Unicode form of the same name is still the same folder.
        base = Path(self.temp.name)
        for disk, typed in (('Harf Kasası', 'harf kasası'),
                            (unicodedata.normalize('NFD', 'İkinci Günlük'), unicodedata.normalize('NFC', 'İkinci Günlük')),
                            (unicodedata.normalize('NFC', 'Üçüncü Şema'), unicodedata.normalize('NFD', 'Üçüncü Şema'))):
            with self.subTest(typed=ascii(typed)):
                folder = base / disk
                (folder / 'notes').mkdir(parents=True)
                if not (base / typed).exists():
                    self.skipTest('this file system keeps the two names apart')
                sent = {'cwd': str(folder)}
                hooks = self.module.make_hooks(base / typed, self.state, is_viewer_submission=lambda: True,
                                               submission_cwd=lambda: sent['cwd'])
                with patch.object(self.module, 'run_hook', return_value='ctx') as bridge:
                    for inside in (folder, folder / 'notes'):
                        sent['cwd'] = str(inside)
                        self.assertEqual(hooks['pre_llm_call'](session_id='s', platform='cli', user_message='m'),
                                         {'context': 'ctx'})
                    self.assertEqual(bridge.call_count, 2)
                    for outside in (base, self.vault, base / 'home'):
                        sent['cwd'] = str(outside)
                        self.assertIsNone(hooks['pre_llm_call'](session_id='s', platform='cli', user_message='m'))
                    self.assertEqual(bridge.call_count, 2)

    def test_viewer_directory_symlink_leaving_vault_is_outside(self):
        outside = Path(self.temp.name) / 'another-project'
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

    def test_inherited_surface_never_admits_an_empty_platform(self):
        # Review 3, finding 3: a hermes-agent run started from a Telegram turn inherits
        # HERMES_SESSION_PLATFORM=telegram; session_surface() reads it while the callback says "".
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

    def test_a_folder_the_plugin_believes_it_can_open_admits_nothing_either(self):
        # Review 3, finding 4: on Windows os.access(R_OK | X_OK) accepts a folder whose "List
        # folder contents" right is denied. Model that answer here: no directory check may decide.
        locked = self.vault / 'Kilitli'
        locked.mkdir()
        hooks = self.module.make_hooks(self.vault, self.state, session_cwd=lambda: str(locked))
        with patch.object(self.module.os, 'access', return_value=True), \
                patch.object(self.module, 'run_hook', return_value='ctx') as run:
            self.assertIsNone(hooks['pre_llm_call'](session_id='kilit', platform='desktop', is_first_turn=True))
            hooks['on_session_finalize'](session_id='kilit')
        run.assert_not_called()

    def test_sessions_counted_before_the_update_end_only_on_attended_channels(self):
        # Review 3, finding 5: the release before this rule counted every turn, so a counted row
        # proves no admission. A row another process consumed must not end the session twice.
        now = time.time()
        rows = {sid: {'platform': platform, 'turns': 3, 'at': now} for sid, platform in
                (('eski-cli', 'cli'), ('eski-desktop', 'desktop'), ('eski-bos', None), ('eski-mm', 'mattermost'),
                 ('eski-tg', 'telegram'))}
        (self.state / self.module.TURNS_FILE).write_text(json.dumps({'schema': 1, 'sessions': rows}), encoding='utf-8')
        with patch.object(self.module, 'run_hook', return_value='') as run:
            hooks = self.module.make_hooks(self.vault, self.state)
            for session in rows:
                hooks['on_session_finalize'](session_id=session, platform='gateway')
        self.assertEqual([c.args[2]['session_id'] for c in run.call_args_list], ['eski-mm'])
        one, two = self.module.make_hooks(self.vault, self.state), self.module.make_hooks(self.vault, self.state)
        with patch.object(self.module, 'run_hook', return_value='') as run:
            one['pre_llm_call'](session_id='ortak', platform='mattermost', is_first_turn=True)
            two['on_session_finalize'](session_id='ortak', platform='gateway')
            one['on_session_finalize'](session_id='ortak', platform='gateway')
        self.assertEqual([c.args[2]['hook_event_name'] for c in run.call_args_list], ['SessionStart', 'SessionEnd'])

    def test_built_in_channels_of_older_hermes_keep_context(self):
        # Review 3, finding 8: Hermes v0.22.2 also ships these chat channels; they had context before.
        canary = self.companion_canary()
        hooks = self.module.make_hooks(self.vault, self.state)
        for platform in ('dingtalk', 'wecom', 'wecom_callback', 'weixin', 'yuanbao'):
            with self.subTest(platform):
                chat = hooks['pre_llm_call'](session_id='kanal-' + platform, user_message='selam', is_first_turn=True,
                                             platform=platform)
                self.assertIn(canary, chat['context'])

    def test_resumed_chat_on_a_local_surface_gets_nothing(self):
        canary = self.companion_canary()
        reader = {'cwd': None}
        hooks = self.module.make_hooks(self.vault, self.state, session_cwd=lambda: reader['cwd'])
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

    def test_refused_turns_do_not_advance_receipt_reminder(self):
        hooks = self.hooks()
        with patch.object(self.module, 'run_hook', return_value='ctx') as run:
            for turn in range(1, self.module.REMINDER_EVERY):
                self.assertIsNone(hooks['pre_llm_call'](session_id='gezen', is_first_turn=turn == 1, platform='cli'))
            result = hooks['pre_llm_call'](session_id='gezen', platform=self.CHAT)
        self.assertEqual(run.call_count, 1)
        self.assertNotIn('[Hafıza]', result['context'])
        stored = json.loads((self.state / self.module.TURNS_FILE).read_text(encoding='utf-8'))
        self.assertEqual(stored['sessions'][hashlib.sha256(b'gezen').hexdigest()]['turns'], 1)

    def test_unlisted_messaging_gateway_outside_vault_keeps_context(self):
        # Mattermost is not in the reminder list; with no cwd and the host outside the vault
        # it received context before this change and still does.
        canary = self.companion_canary()
        outside = Path(self.temp.name) / 'Gateway Kurulumu'
        outside.mkdir()
        os.chdir(outside)
        for reader in (None, lambda: None):
            with self.subTest(reader=reader):
                hooks = self.module.make_hooks(self.vault, self.state, session_cwd=reader)
                chat = hooks['pre_llm_call'](session_id='mm', user_message='selam', is_first_turn=True,
                                             platform='mattermost')
                self.assertIn(canary, chat['context'])

    def test_refused_session_never_ends_in_the_vault(self):
        outside = Path(self.temp.name) / 'Başka Proje'
        outside.mkdir()
        hooks = self.hooks(session_cwd=lambda: str(outside))
        with patch.object(self.module, 'run_hook', return_value='') as run:
            self.assertIsNone(hooks['pre_llm_call'](session_id='dis', platform='desktop', is_first_turn=True))
            hooks['on_session_finalize'](session_id='dis')
            hooks['on_session_finalize'](session_id='dis')  # a consumed row is not evidence either
            self.assertIsNone(hooks['pre_llm_call'](session_id='eski-dis', platform='desktop', is_first_turn=True))
            later = time.time() + self.module.TURNS_KEEP_SECONDS + 3600
            with patch.object(self.module.time, 'time', return_value=later):
                self.module.make_hooks(self.vault, self.state)['on_session_finalize'](session_id='eski-dis')
        self.assertEqual(run.call_count, 0)

    def test_first_admitted_turn_sets_attendance(self):
        outside = Path(self.temp.name) / 'Başka Proje'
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

    def test_configured_receipt_gate_on_preserves_suffix_off_and_held_silence_it(self):
        hooks = self.hooks()
        every = self.module.REMINDER_EVERY
        due = {'turns': every, 'platform': self.CHAT}
        with patch.object(self.module, '_update_turns', return_value=due):
            for value in ('on', 'off', 'unknown'):
                (self.vault / '.beyin-parts.json').write_text(json.dumps({'parts': {'jobs/receipt-gate': value}}))
                result = hooks['pre_llm_call'](session_id='long', turn_id=value, user_message='klima',
                                               is_first_turn=False, platform=self.CHAT)
                text = result['context']
                self.assertIn('klima', text.lower())
                if value == 'on':
                    self.assertTrue(text.endswith('\n\n' + self.module.REMINDER.format(n=every)))
                else:
                    self.assertNotIn('[Hafıza]', text)

    def test_receipt_reminder_every_nth_user_turn(self):
        hooks = self.hooks()
        seen = []
        with patch.object(self.module, 'run_hook', return_value='ctx'):
            for turn in range(1, self.module.REMINDER_EVERY * 2 + 1):
                result = hooks['pre_llm_call'](session_id='long', turn_id=str(turn), user_message='devam', is_first_turn=turn == 1,
                                               platform=self.CHAT)
                seen.append('[Hafıza]' in result['context'])
        reminders = [i + 1 for i, hit in enumerate(seen) if hit]
        self.assertEqual(reminders, [self.module.REMINDER_EVERY, self.module.REMINDER_EVERY * 2])
        with patch.object(self.module, 'run_hook', return_value=''):
            result = hooks['pre_llm_call'](session_id='long', turn_id='x', user_message='devam', is_first_turn=False,
                                           platform=self.CHAT)
        self.assertIsNone(result, 'No adapter context and no reminder due means no injection')

    def chat_reminders(self, texts, session):
        """The turns of one attended chat that got the reminder; the hook itself is stubbed."""
        hooks = self.module.make_hooks(self.vault, self.state)
        hits = []
        with patch.object(self.module, 'run_hook', return_value='ctx'):
            for turn, text in enumerate(texts, 1):
                result = hooks['pre_llm_call'](session_id=session, user_message=text, is_first_turn=turn == 1,
                                               platform=self.CHAT)
                hits += [turn] if '[Hafıza]' in result['context'] else []
        return hits

    def test_opt_out_tag_ends_the_receipt_reminder_for_the_session(self):
        every = self.module.REMINDER_EVERY
        plain = ['devam'] * (every * 2)
        self.assertEqual(self.chat_reminders(plain, 'duz'), [every, every * 2])
        for name, at, tag in (('ilk', 1, '[kaydetme]'), ('orta', 5, '[KAYDETME]'), ('tam', every, '[kaydetme]'),
                              ('alias', 1, '[nosave]')):
            with self.subTest(at=at, tag=tag):
                texts = list(plain)
                texts[at - 1] = tag + ' özel bir konu'
                self.assertEqual(self.chat_reminders(texts, name), [])
        stored = json.loads((self.state / self.module.TURNS_FILE).read_text(encoding='utf-8'))['sessions']
        self.assertEqual([key for key, row in stored.items() if 'opt_out' in row],
                         [hashlib.sha256(name.encode()).hexdigest() for name in ('ilk', 'orta', 'tam', 'alias')])
        self.assertNotIn('özel', json.dumps(stored, ensure_ascii=False))
        hook = load(SCRIPTS / 'beyin_v3_hook.py', 'test_hermes_opt_out_hook')
        self.assertEqual(self.module.OPT_OUT_TAGS, hook.OPT_OUT_TAGS)

    def test_opt_out_survives_restarts_and_the_pruned_marker(self):
        # The hook writes the marker, also for a local turn this plugin never counts. Retention
        # removes it after a week, so a chat that goes on keeps the choice with its turn count.
        payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'uzun', 'prompt': '[kaydetme] özel',
                   'cwd': str(self.vault)}
        self.module.run_hook(self.vault, self.state, payload)
        marker = self.state / 'correction-cues' / f"hermes-{hashlib.sha256(b'uzun').hexdigest()[:24]}.optout"
        self.assertTrue(marker.is_file())
        self.assertEqual(self.chat_reminders(['devam'], 'uzun'), [])
        marker.unlink()
        self.assertEqual(self.chat_reminders(['devam'] * (self.module.REMINDER_EVERY * 2), 'uzun'), [])

    def test_switches_that_silence_the_reminder_elsewhere_silence_it_here(self):
        every = self.module.REMINDER_EVERY
        for name in ('BEYIN_V3_NO_RECEIPT_REMINDER', 'BEYIN_V3_SKIP', 'BEYIN_V3_INTERNAL'):
            with self.subTest(name=name), patch.dict(os.environ, {name: '1'}):
                self.assertEqual(self.chat_reminders(['devam'] * every, name), [])
        hooks = self.hooks()
        due = {'turns': every, 'platform': self.CHAT}
        for profile, expected in (('normal', True), ('manual', False)):
            self.assertEqual(self.cli('preferences', '--profile', profile).returncode, 0)
            with self.subTest(profile=profile), patch.object(self.module, '_update_turns', return_value=due):
                result = hooks['pre_llm_call'](session_id=profile, user_message='klima', is_first_turn=False,
                                               platform=self.CHAT)
                self.assertEqual('[Hafıza]' in (result or {}).get('context', ''), expected)

    def test_reminder_cadence_survives_gateway_restart(self):
        # A gateway restart rebuilds the hooks; the session's turn count must carry over, or a
        # chat that spans restarts never reaches the reminder turn.
        self.module.save_platforms(self.state, attended=['telegram'])  # a personal chat (#350)
        every = self.module.REMINDER_EVERY
        seen = []
        with patch.object(self.module, 'run_hook', return_value='ctx'):
            for turn in range(1, every + 1):
                if turn in (2, every - 1):
                    hooks = self.module.make_hooks(self.vault, self.state)  # restart
                elif turn == 1:
                    hooks = self.module.make_hooks(self.vault, self.state)
                result = hooks['pre_llm_call'](session_id='tg-uzun', turn_id=str(turn), user_message='devam',
                                               is_first_turn=turn == 1, platform='telegram')
                seen.append('[Hafıza]' in result['context'])
        self.assertEqual([i + 1 for i, hit in enumerate(seen) if hit], [every])
        stored = json.loads((self.state / self.module.TURNS_FILE).read_text(encoding='utf-8'))
        self.assertEqual(stored['sessions'][hashlib.sha256(b'tg-uzun').hexdigest()]['turns'], every)

    def test_finalize_after_restart_keeps_first_turn_platform(self):
        # Hermes reports a generic platform at finalize; after a restart only the stored
        # first-turn platform can tell that the session is an unattended chat.
        before = self.module.make_hooks(self.vault, self.state)
        with patch.object(self.module, 'run_hook', return_value=''):
            before['pre_llm_call'](session_id='tg-2', turn_id='1', user_message='selam', is_first_turn=True, platform='telegram')
        after = self.module.make_hooks(self.vault, self.state)  # restart
        with patch.object(self.module, 'run_hook', return_value='') as run:
            after['on_session_finalize'](session_id='tg-2', platform='gateway')
        events = [(c.args[2]['session_id'], c.args[2]['hook_event_name']) for c in run.call_args_list]
        self.assertNotIn(('tg-2', 'SessionEnd'), events)
        stored = json.loads((self.state / self.module.TURNS_FILE).read_text(encoding='utf-8'))
        self.assertNotIn(hashlib.sha256(b'tg-2').hexdigest(), stored['sessions'], 'a finalized session leaves the turn file')

    def test_damaged_turn_file_counts_from_memory(self):
        (self.state / self.module.TURNS_FILE).write_text('{bozuk', encoding='utf-8')
        hooks = self.hooks()
        with patch.object(self.module, 'run_hook', return_value='ctx'):
            for turn in range(1, self.module.REMINDER_EVERY + 1):
                result = hooks['pre_llm_call'](session_id='x', turn_id=str(turn), user_message='m', is_first_turn=turn == 1,
                                               platform=self.CHAT)
        self.assertIn('[Hafıza]', result['context'])

    def test_turn_file_keeps_only_recent_sessions(self):
        old = {'sessions': {'eski': {'platform': 'cli', 'turns': 3, 'at': 1.0}}}
        (self.state / self.module.TURNS_FILE).write_text(json.dumps(old), encoding='utf-8')
        hooks = self.hooks()
        with patch.object(self.module, 'run_hook', return_value=''):
            hooks['pre_llm_call'](session_id='yeni', turn_id='1', user_message='m', is_first_turn=True, platform=self.CHAT)
        stored = json.loads((self.state / self.module.TURNS_FILE).read_text(encoding='utf-8'))
        self.assertEqual(list(stored['sessions']), [hashlib.sha256(b'yeni').hexdigest()])


    def test_unattended_platforms_configuration_and_override(self):
        # 1. Default: slack is unattended
        default_unattended = self.module.resolve_unattended_platforms(self.vault, self.state)
        self.assertIn('slack', default_unattended)
        self.assertIn('a2a', default_unattended)

        # 2. Mark slack as attended (e.g. personal assistant usage, #350)
        saved = self.module.save_platforms(self.state, attended=['slack'])
        self.assertEqual(saved['attended'], ['slack'])
        effective = self.module.resolve_unattended_platforms(self.vault, self.state)
        self.assertNotIn('slack', effective)

        hooks = self.module.make_hooks(self.vault, self.state)
        with patch.object(self.module, 'run_hook', return_value='') as run:
            hooks['pre_llm_call'](session_id='slack-1', turn_id='1', user_message='selam', is_first_turn=True, platform='slack')
            hooks['on_session_finalize'](session_id='slack-1', platform='gateway')
        events = [(c.args[2]['session_id'], c.args[2]['hook_event_name']) for c in run.call_args_list]
        self.assertIn(('slack-1', 'SessionEnd'), events, 'Attended slack session must be receipt-tracked')

        # Receipt reminder on turn 15 for attended slack
        with patch.object(self.module, 'run_hook', return_value='ctx'):
            for turn in range(1, self.module.REMINDER_EVERY + 1):
                turn_res = hooks['pre_llm_call'](session_id='slack-long', turn_id=str(turn),
                                                user_message='mesaj', is_first_turn=(turn == 1), platform='slack')
            self.assertIn('[Hafıza]', turn_res['context'])

        # 3. Add custom bot as unattended
        self.module.save_platforms(self.state, unattended=['custom-bot'])
        effective = self.module.resolve_unattended_platforms(self.vault, self.state)
        self.assertIn('custom-bot', effective)
        self.assertNotIn('slack', effective)

        with patch.object(self.module, 'run_hook', return_value='') as run:
            hooks['pre_llm_call'](session_id='bot-1', turn_id='1', user_message='is', is_first_turn=True, platform='custom-bot')
            hooks['on_session_finalize'](session_id='bot-1', platform='gateway')
        events = [(c.args[2]['session_id'], c.args[2]['hook_event_name']) for c in run.call_args_list]
        self.assertNotIn(('bot-1', 'SessionEnd'), events, 'Custom unattended bot must not be receipt-tracked')
        self.assertEqual(run.call_args.args[2]['cwd'], str(self.vault.resolve()))

        # 4. Corrupt state file fails open safely
        (self.state / 'hermes-platforms.json').write_text('{broken json', encoding='utf-8')
        conf, valid = self.module.read_platforms(self.state, self.vault)
        self.assertFalse(valid)
        self.assertEqual(conf, {'attended': [], 'unattended': []})
        fallback = self.module.resolve_unattended_platforms(self.vault, self.state)
        self.assertEqual(fallback, self.module.DEFAULT_UNATTENDED_PLATFORMS)

        # 5. Reset platforms via CLI
        cli_res = self.cli('preferences', '--hermes-reset-platforms')
        self.assertEqual(cli_res.returncode, 0, cli_res.stderr)
        data_reset = json.loads(cli_res.stdout)
        self.assertEqual(data_reset['status'], 'saved')
        self.assertEqual(data_reset['hermes_platforms']['attended'], [])
        self.assertEqual(data_reset['hermes_platforms']['unattended'], [])

        # 6. Set attended platform via CLI
        cli_set = self.cli('preferences', '--hermes-attended-platform', 'slack')
        self.assertEqual(cli_set.returncode, 0, cli_set.stderr)
        data_set = json.loads(cli_set.stdout)
        self.assertEqual(data_set['status'], 'saved')
        self.assertEqual(data_set['hermes_platforms']['attended'], ['slack'])
        self.assertNotIn('slack', data_set['hermes_platforms']['effective_unattended'])

    def test_platform_settings_are_local_and_invalid_shape_is_reported(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.vault / '.beyin-hermes.json').write_text(json.dumps({'attended': ['slack']}))
        self.assertIn('slack', self.module.resolve_unattended_platforms(self.vault, self.state))
        path = self.state / 'hermes-platforms.json'
        path.write_text(json.dumps({'attended': 'slack'}))
        self.assertFalse(self.module.read_platforms(self.state)[1])
        self.module.save_platforms(self.state, attended=['slack'])
        self.module.save_platforms(self.state, reset=True)
        self.assertIn('slack', self.module.resolve_unattended_platforms(self.vault, self.state))

    def test_platform_reset_reports_write_failure(self):
        self.state.mkdir(parents=True, exist_ok=True)
        self.module.save_platforms(self.state, attended=['slack'])
        with patch.object(Path, 'unlink', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                self.module.save_platforms(self.state, reset=True)


if __name__ == '__main__':
    unittest.main()
