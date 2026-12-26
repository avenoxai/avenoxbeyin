"""Hermes harness contract: who gets context, durable turn counts, the adapter process, an installed plugin.

Synthetic sessions only: no Hermes account, user data or network."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_in_process import beyin_here
from v3_package_helpers import (ROOT, ScratchDirectory, inherited_env, isolated_env, patient_install, run_installer,
                                run_python)

SCRIPTS = ROOT / 'template/.claude/scripts'
MODULE = SCRIPTS / 'beyin_v3_hermes.py'
CHAT = 'mattermost'  # an attended messaging channel: it gets context, reminders and SessionEnd
COMPANION = '🔮 850-Companion'
LOCAL_CONTEXT = 'hermes-local-context.json'


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def key(session):
    return hashlib.sha256(session.encode('utf-8')).hexdigest()


class FakeHermesContext:
    """Minimal stand-in for hermes-agent's plugin ctx: ``register_hook`` and optional readers."""

    def __init__(self, **readers):
        self.hooks = {}
        for name, reader in readers.items():
            setattr(self, name, reader)

    def register_hook(self, name, function):
        self.hooks.setdefault(name, []).append(function)


class HermesCase(unittest.TestCase):
    """The checkout's plugin module over an empty vault; the adapter process is replaced by `self.run`."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='hermes-synthetic-')
        self.addCleanup(temporary.cleanup)
        # make_hooks resolves state; macOS tempfile paths can be under /var -> /private/var.
        self.root = Path(temporary.name).resolve()
        home = self.root / 'home'
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.outside = self.root / 'Başka Proje'
        for folder in (home, self.vault / 'notes', self.state, self.outside):
            folder.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, inherited_env(
            HOME=str(home), USERPROFILE=str(home), BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1'), clear=True))
        self.module = load(MODULE, 'test_hermes')
        self.file = self.state / self.module.TURNS_FILE
        self.replace_adapter()

    def replace_adapter(self):
        self.run = self.enterContext(patch.object(self.module, 'run_hook', return_value='ctx'))

    def hooks(self, **readers):
        return self.module.make_hooks(self.vault, self.state, **readers)

    def turn(self, hooks, session='synthetic-session', **kw):
        kw.setdefault('platform', CHAT)
        return hooks['pre_llm_call'](**{'session_id': session, 'user_message': 'synthetic prompt', **kw})

    def end(self, hooks, session='synthetic-session', **kw):
        # Hermes reports a generic platform at finalize.
        return hooks['on_session_finalize'](**{'session_id': session, 'platform': 'gateway', **kw})

    def payloads(self):
        return [call.args[2] for call in self.run.call_args_list]

    def events(self):
        return [(payload['session_id'], payload['hook_event_name']) for payload in self.payloads()]

    def attend(self, *platforms):
        self.module.save_platforms(self.state, attended=list(platforms))

    def stored(self):
        return json.loads(self.file.read_text(encoding='utf-8'))['sessions']

    def seed(self, session='synthetic-session', turns=14, platform='cli', at=None):
        self.file.write_text(json.dumps({'schema': 1, 'sessions': {
            session: {'turns': turns, 'platform': platform, 'at': time.time() if at is None else at}
        }}), encoding='utf-8')

    def reminded(self, results, first=1):
        """The turn numbers that carried the receipt reminder."""
        return [number for number, result in enumerate(results, first) if '[Hafıza]' in result['context']]


class HermesScopeTest(HermesCase):
    def test_a_local_session_gets_nothing_wherever_hermes_says_it_is(self):
        # Hermes fills session_cwd() with the gateway default when a client names no workspace, and
        # with a remote path for an SSH workspace. No reported directory admits a turn, also where
        # the system claims that the plugin may open it (Windows answers so for a locked folder).
        readers = {'vault': lambda: str(self.vault), 'subfolder': lambda: str(self.vault / 'notes'),
                   'outside': lambda: str(self.outside), 'unknown': lambda: '', 'no-api': None}
        self.enterContext(patch.object(self.module.os, 'access', return_value=True))
        for platform in ('cli', 'tui', 'gui', 'desktop', 'acp', 'tool', 'oneshot', 'local',
                         'api_server', 'msgraph_webhook', 'yeni-yuzey'):
            for name, reader in readers.items():
                with self.subTest(platform=platform, cwd=name):
                    hooks, session = self.hooks(session_cwd=reader), f'yerel-{platform}-{name}'
                    self.assertIsNone(self.turn(hooks, session, platform=platform, is_first_turn=True))
                    self.assertIsNone(self.turn(hooks, session, platform=platform, cwd=str(self.vault)))
                    self.end(hooks, session, cwd=str(self.vault))
                    self.end(hooks, session)  # a consumed row is not evidence either
        self.run.assert_not_called()

    def test_messaging_channels_keep_context_wherever_the_gateway_runs(self):
        # The last five are channels that Hermes v0.22.2 also ships.
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.outside)
        for platform in ('telegram', 'mattermost', 'webhook', 'dingtalk', 'wecom', 'wecom_callback', 'weixin',
                         'yuanbao'):
            for reader in (None, lambda: None, lambda: str(self.outside)):
                with self.subTest(platform=platform, reader=reader):
                    self.assertEqual(self.turn(self.hooks(session_cwd=reader), platform=platform), {'context': 'ctx'})

    def test_inherited_surface_never_admits_an_empty_platform(self):
        # A hermes-agent run started from a Telegram turn inherits HERMES_SESSION_PLATFORM=telegram;
        # session_surface() reads it while the callback says "".
        for extra in ({'platform': ''}, {}):
            for surface in ('telegram', 'cli', ''):
                for cwd in ('', str(self.vault)):
                    with self.subTest(extra=extra, surface=surface, cwd=cwd):
                        ctx = FakeHermesContext(session_cwd=lambda: cwd, session_surface=lambda: surface)
                        self.register(ctx)
                        self.assertIsNone(ctx.hooks['pre_llm_call'][0](
                            session_id='tek', user_message='m', is_first_turn=True, **extra))
        self.run.assert_not_called()

    def register(self, ctx):
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        self.module.register(ctx, vault=self.vault, state=self.state)

    def test_verified_native_viewer_uses_this_submission_including_on_attach(self):
        origin = {'cwd': str(self.vault), 'viewer': True}
        ctx = FakeHermesContext(session_cwd=lambda: str(self.vault), is_viewer_submission=lambda: origin['viewer'],
                                submission_cwd=lambda: origin['cwd'])
        self.register(ctx)
        before, finalize = ctx.hooks['pre_llm_call'][0], ctx.hooks['on_session_finalize'][0]
        event = dict(session_id='resumed', platform='telegram', user_message='test', cwd=str(self.vault))
        self.assertEqual(before(**event, is_first_turn=True), {'context': 'ctx'})
        self.assertEqual(self.events(), [('resumed', 'SessionStart')])
        for directory in (str(self.outside), None, '', 'notes', str(self.vault / 'absent'),
                          str(self.vault / '.beyin-runtime.json')):
            origin['cwd'] = directory
            with self.subTest(directory=directory):
                self.assertIsNone(before(**event))
        self.assertEqual(self.run.call_count, 1)
        origin['cwd'] = str(self.vault / 'notes')
        self.assertEqual(before(**event), {'context': 'ctx'})
        self.assertEqual((self.payloads()[-1]['hook_event_name'], self.payloads()[-1]['cwd']),
                         ('UserPromptSubmit', str((self.vault / 'notes').resolve())))
        finalize(session_id='resumed', platform='gateway')
        self.assertEqual(self.run.call_count, 2)
        origin.update(viewer=False, cwd=None)
        self.assertEqual(before(**event, is_first_turn=True), {'context': 'ctx'})
        self.assertEqual(self.run.call_count, 3)

    def test_viewer_directory_symlink_leaving_vault_is_outside(self):
        link = self.vault / 'link'
        try:
            link.symlink_to(self.outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('directory symlink unavailable')
        hooks = self.hooks(is_viewer_submission=lambda: True, submission_cwd=lambda: str(link))
        self.assertIsNone(self.turn(hooks, platform='cli', cwd=str(self.vault)))
        self.run.assert_not_called()

    def test_viewer_with_partial_or_failing_host_provenance_stays_quiet(self):
        def unavailable():
            raise RuntimeError('private directory')

        def inside():
            return str(self.vault)

        for origin, directory in ((None, inside), (lambda: True, None), (lambda: None, inside), (unavailable, inside),
                                  (lambda: True, unavailable)):
            hooks = self.hooks(is_viewer_submission=origin, submission_cwd=directory)
            self.assertIsNone(self.turn(hooks, platform='telegram', cwd=str(self.vault)))
        self.run.assert_not_called()

    def test_checkpoints_carry_the_chat_directory_and_never_the_gateway_folder(self):
        # The gateway's process directory is the Hermes install folder; without a cwd the
        # adapter records that folder as the project of every chat checkpoint.
        self.attend('telegram', 'custom-bot', 'desktop', 'cli')
        ctx = FakeHermesContext()
        self.register(ctx)
        before, finalize = ctx.hooks['pre_llm_call'][0], ctx.hooks['on_session_finalize'][0]
        vault, workspace = str(self.vault), str(self.outside)
        ctx_reader = FakeHermesContext(session_cwd=lambda: workspace)
        self.register(ctx_reader)
        reading = ctx_reader.hooks['pre_llm_call'][0], ctx_reader.hooks['on_session_finalize'][0]
        for number, (hooks, platform, extra, expected) in enumerate((
                ((before, finalize), 'telegram', {}, vault), ((before, finalize), 'custom-bot', {}, vault),
                ((before, finalize), CHAT, {'cwd': str(self.vault / 'notes')}, str(self.vault / 'notes')),
                (reading, 'telegram', {}, workspace), (reading, CHAT, {}, workspace),
                (reading, 'telegram', {'cwd': vault}, vault), (reading, 'telegram', {'cwd': 'relative/path'},
                                                               'relative/path'),
                # Configuring a local label never makes it a gateway.
                (reading, 'desktop', {}, None), (reading, 'cli', {}, None), (reading, 'unknown', {}, None))):
            with self.subTest(number, platform=platform, extra=extra):
                self.run.reset_mock()
                hooks[0](session_id=str(number), platform=platform, is_first_turn=True, **extra)
                hooks[1](session_id=str(number), platform='gateway')
                self.assertEqual([(payload['hook_event_name'], payload['cwd']) for payload in self.payloads()],
                                 [('SessionStart', expected), ('SessionEnd', expected)] if expected else [])

    def test_directory_of_a_chat_is_forgotten_with_its_session_and_never_stored(self):
        hooks = self.hooks()
        self.turn(hooks, 'chat', cwd=str(self.outside))
        self.turn(hooks, 'restarted', cwd=str(self.outside))
        for record in self.stored().values():
            self.assertEqual(set(record), {'platform', 'turns', 'at'})
        self.end(hooks, 'chat')
        self.assertEqual(self.payloads()[-1]['cwd'], str(self.outside))
        calls = self.run.call_count
        self.end(hooks, 'chat')
        self.assertEqual(self.run.call_count, calls, 'a consumed session ends once')
        self.end(self.hooks(), 'restarted')
        self.assertEqual(self.payloads()[-1]['cwd'], str(self.vault), 'after a restart, the vault')

    def test_a_refusing_directory_reader_is_logged_without_its_message(self):
        def refused():
            raise RuntimeError('scope refused')

        with self.assertLogs(self.module.LOGGER, level='WARNING') as logs:
            self.turn(self.hooks(session_cwd=refused), platform='telegram')
        self.assertEqual(self.payloads()[0]['cwd'], '')
        self.assertNotIn('scope refused', '\n'.join(logs.output))

    def test_finalize_skips_receipt_tracking_on_unattended_platforms(self):
        # Cron and chat-gateway sessions never write receipts; queuing SessionEnd for them
        # would flag a "missing receipt" on every later Desktop start.
        hooks = self.hooks()
        for platform in ('telegram', 'a2a', 'cron', CHAT, 'cli'):
            self.turn(hooks, platform, platform=platform, is_first_turn=True)
        for session in ('telegram', 'a2a', 'cron', CHAT, 'cli', 'never-seen'):
            self.end(hooks, session)
        self.assertEqual([session for session, event in self.events() if event == 'SessionEnd'], [CHAT])
        self.assertNotIn(key('telegram'), self.stored(), 'a finalized session leaves the turn file')

    def test_sessions_counted_before_the_update_end_only_on_attended_channels(self):
        # An older release counted every turn, so a counted row proves no admission.
        now = time.time()
        rows = {sid: {'platform': platform, 'turns': 3, 'at': now} for sid, platform in
                (('eski-cli', 'cli'), ('eski-desktop', 'desktop'), ('eski-bos', None), ('eski-mm', 'mattermost'),
                 ('eski-tg', 'telegram'))}
        self.file.write_text(json.dumps({'schema': 1, 'sessions': rows}), encoding='utf-8')
        hooks = self.hooks()
        for session in rows:
            self.end(hooks, session)
        self.assertEqual(self.events(), [('eski-mm', 'SessionEnd')])
        # A row another process consumed must not end the session twice.
        self.run.reset_mock()
        one, two = self.hooks(), self.hooks()
        self.turn(one, 'ortak', is_first_turn=True)
        self.end(two, 'ortak')
        self.end(one, 'ortak')
        self.assertEqual(self.events(), [('ortak', 'SessionStart'), ('ortak', 'SessionEnd')])

    def test_resumed_chat_on_a_local_surface_gets_nothing(self):
        hooks = self.hooks(session_cwd=lambda: str(self.vault))
        self.turn(hooks, 'sohbet', platform='telegram', is_first_turn=True)
        for platform in ('cli', 'tui'):
            self.assertIsNone(self.turn(hooks, 'sohbet', platform=platform, conversation_history=[
                {'role': 'user', 'content': 'ctx'}]))
        self.assertEqual(self.run.call_count, 1)
        record = self.stored()[key('sohbet')]
        self.assertEqual((record['platform'], record['turns']), ('telegram', 1), 'attendance keeps the first platform')

    def test_refused_turns_neither_count_nor_set_attendance(self):
        every, hooks = self.module.REMINDER_EVERY, self.hooks()
        for number in range(1, every):
            self.assertIsNone(self.turn(hooks, 'gezen', platform='cli', is_first_turn=number == 1))
        self.assertNotIn('[Hafıza]', self.turn(hooks, 'gezen')['context'])
        self.assertEqual(self.stored()[key('gezen')]['turns'], 1)
        # The first admitted turn sets the platform: a chat session gets no reminder and no end.
        self.assertIsNone(self.turn(hooks, 'gecis', platform='cli', is_first_turn=True))
        self.assertEqual(self.reminded([self.turn(hooks, 'gecis', platform='telegram') for _ in range(every)]), [])
        self.end(hooks, 'gecis')
        self.assertNotIn(('gecis', 'SessionEnd'), self.events())

    def test_malformed_turns_are_forwarded_safely_or_ignored(self):
        hooks = self.hooks()
        for session in ('', None):
            self.assertIsNone(self.turn(hooks, session, is_first_turn=True))
            self.assertIsNone(self.end(hooks, session))
        self.run.assert_not_called()
        self.run.return_value = ''
        self.assertIsNone(self.turn(hooks, user_message=['not', 'a', 'string'], is_first_turn=None),
                          'no adapter context and no reminder due means no injection')
        payload, = self.payloads()
        self.assertEqual(payload['hook_event_name'], 'UserPromptSubmit', 'unknown first turn must not claim a start')
        self.assertEqual(payload['prompt'], '')

    def test_registration_needs_a_readable_runtime_file(self):
        absent = FakeHermesContext()
        self.module.register(absent, vault=self.root / 'nowhere')
        self.assertEqual(absent.hooks, {}, 'an absent vault must register nothing, never raise')
        runtime = self.vault / '.beyin-runtime.json'
        pin = json.dumps({'state': str(self.state)}).encode('utf-8')
        for content in (pin, b'\xef\xbb\xbf' + pin):
            runtime.write_bytes(content)
            ctx = FakeHermesContext()
            self.module.register(ctx, vault=self.vault)
            self.assertEqual(sorted(ctx.hooks), ['on_session_finalize', 'pre_llm_call'])
            self.assertEqual(runtime.read_bytes(), content)
        for broken in ('{not json', '[]', '{"state": ""}', '{"state": "relative/state"}', '{"schema": 1}'):
            with self.subTest(broken):
                runtime.write_text(broken, encoding='utf-8')
                ctx = FakeHermesContext()
                with self.assertLogs(self.module.LOGGER, level='WARNING') as logs:
                    self.module.register(ctx, vault=self.vault)
                self.assertEqual(ctx.hooks, {})
                self.assertIn('runtime', logs.output[0])
                self.assertNotIn(broken, '\n'.join(logs.output), 'runtime contents must not be logged')

    def test_register_records_the_local_interface_and_the_digest_of_the_loaded_module(self):
        path = self.vault / 'beyin_v3_hermes.py'
        for name in (path.name, 'beyin_v3_files.py', 'beyin_v3_update.py'):  # it writes through its neighbours
            path.with_name(name).write_bytes((SCRIPTS / name).read_bytes())
        self.module = load(path, 'hermes_before_update')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        path.write_bytes(b'# updated')
        for ctx, enabled in ((FakeHermesContext(), False),
                             (FakeHermesContext(is_viewer_submission=bool, submission_cwd=str), True)):
            self.register(ctx)
            recorded = json.loads((self.state / LOCAL_CONTEXT).read_text(encoding='utf-8'))
            self.assertEqual((recorded['enabled'], recorded['module_sha256']), (enabled, digest))

    def test_unattended_platforms_follow_the_settings_of_this_state(self):
        def effective():
            return self.module.resolve_unattended_platforms(self.vault, self.state)

        self.assertLessEqual({'slack', 'a2a', 'telegram', 'cron'}, effective())
        (self.vault / '.beyin-hermes.json').write_text(json.dumps({'attended': ['slack']}))
        self.assertIn('slack', effective(), 'a file in the vault is no setting')
        self.assertEqual(self.module.save_platforms(self.state, attended=['slack'])['attended'], ['slack'])
        self.module.save_platforms(self.state, unattended=['custom-bot'])
        self.assertNotIn('slack', effective())
        self.assertIn('custom-bot', effective())
        # A personal chat is tracked and reminded; the custom bot is not (#350).
        for platform, tracked in (('slack', True), ('custom-bot', False)):
            hooks = self.hooks()
            results = [self.turn(hooks, platform, platform=platform) for _ in range(self.module.REMINDER_EVERY)]
            self.end(hooks, platform)
            self.assertEqual(bool(self.reminded(results)), tracked)
            self.assertEqual((platform, 'SessionEnd') in self.events(), tracked)
        path = self.state / 'hermes-platforms.json'
        for broken in ('{broken json', json.dumps({'attended': 'slack'})):
            path.write_text(broken, encoding='utf-8')
            self.assertEqual(self.module.read_platforms(self.state, self.vault),
                             ({'attended': [], 'unattended': []}, False))
            self.assertEqual(effective(), self.module.DEFAULT_UNATTENDED_PLATFORMS)
        self.attend('slack')
        with patch.object(os, 'unlink', side_effect=PermissionError('locked')), self.assertRaises(PermissionError):
            self.module.save_platforms(self.state, reset=True)
        self.module.save_platforms(self.state, reset=True)
        self.assertIn('slack', effective())


class HermesTurnStateTest(HermesCase):
    """The durable turn count behind the receipt reminder."""

    def refuse_writes(self):
        return patch.object(self.module.os, 'replace', side_effect=PermissionError('synthetic private path'))

    def warns(self):
        return self.assertLogs(self.module.LOGGER, level='WARNING')

    def test_cadence_survives_gateway_restarts(self):
        # A gateway restart rebuilds the hooks; a chat that spans restarts must reach the reminder turn.
        self.attend('telegram')
        every, results = self.module.REMINDER_EVERY, []
        for number in range(1, every * 2 + 1):
            if number in (1, 2, every - 1):
                hooks = self.hooks()
            results.append(self.turn(hooks, platform='telegram', is_first_turn=number == 1))
        self.assertEqual(self.reminded(results), [every, every * 2])
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], every * 2)

    def test_finalize_after_restart_keeps_first_turn_platform(self):
        # After a restart only the stored first-turn platform tells that the chat is unattended.
        self.turn(self.hooks(), platform='telegram', is_first_turn=True)
        self.end(self.hooks())
        self.assertEqual(self.events(), [('synthetic-session', 'SessionStart')])
        self.assertNotIn(key('synthetic-session'), self.stored())

    def test_failed_replace_does_not_repeat_turn_15_and_recovers_pending_delta(self):
        self.seed()
        original = self.file.read_bytes()
        hooks = self.hooks()
        with self.refuse_writes(), self.warns() as logs:
            results = [self.turn(hooks) for _ in range(17)]
        self.assertEqual(self.reminded(results, 15), [15, 30])
        self.assertEqual(self.file.read_bytes(), original)
        self.assertNotIn('synthetic private path', '\n'.join(logs.output))
        # Another process can commit while this process retains unwritten increments.
        self.turn(self.hooks())
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 33)

    def test_legacy_ids_rewritten_as_hashes_without_resetting_cadence(self):
        session = 'synthetic-private-chat-id-987654'
        self.seed(session=session)
        self.assertIn('15. mesaj', self.turn(self.hooks(), session)['context'])
        data = json.loads(self.file.read_text(encoding='utf-8'))
        self.assertEqual((data['schema'], data['sessions'][key(session)]['turns']), (2, 15))
        for path in self.state.iterdir():
            if path.is_file():
                self.assertNotIn(session.encode(), path.read_bytes())
                self.assertNotIn(b'synthetic prompt', path.read_bytes())

    def test_unreadable_existing_file_is_not_replaced_and_memory_advances(self):
        self.seed()
        hooks = self.hooks()
        self.turn(hooks)  # learn committed turn 15 before read failure
        original = self.file.read_bytes()
        read_text = Path.read_text

        def read(path, *args, **kwargs):
            if path == self.file:
                raise PermissionError('synthetic private path')
            return read_text(path, *args, **kwargs)

        with patch.object(Path, 'read_text', read), self.warns():
            results = [self.turn(hooks) for _ in range(15)]
        self.assertEqual(self.reminded(results, 16), [30])
        self.assertEqual(self.file.read_bytes(), original)
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 31)

    def test_corrupt_file_counts_in_memory_without_destroying_evidence(self):
        self.file.write_bytes(b'{synthetic malformed')
        hooks = self.hooks()
        with self.warns():
            results = [self.turn(hooks) for _ in range(30)]
        self.assertEqual(self.reminded(results), [15, 30])
        self.assertEqual(self.file.read_bytes(), b'{synthetic malformed')

    def test_expired_state_is_not_resumed_and_cache_cannot_resurrect_finalized_state(self):
        self.seed(at=time.time() - self.module.TURNS_KEEP_SECONDS - 1)
        one = self.hooks()
        self.assertNotIn('[Hafıza]', self.turn(one)['context'])
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 1)
        self.end(self.hooks())
        self.turn(one)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 1)

    def test_successful_finalize_does_not_override_another_process_reopening_session(self):
        self.seed()
        one = self.hooks()
        self.end(one)
        self.turn(self.hooks(), is_first_turn=True, platform='telegram')
        self.turn(one)
        record = self.stored()[key('synthetic-session')]
        self.assertEqual((record['turns'], record['platform']), (2, 'telegram'))

    def test_failed_finalize_keeps_unattended_platform_and_does_not_resume_stale_count(self):
        self.seed(platform='telegram')
        repeated, resumed = self.hooks(), self.hooks()
        with self.refuse_writes(), self.warns():
            self.end(resumed)
            for _ in range(2):
                self.end(repeated)
        self.end(repeated)
        self.run.assert_not_called()
        self.assertNotIn(key('synthetic-session'), self.stored())
        self.turn(resumed, is_first_turn=True)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 1)

    def test_failed_finalize_discards_unwritten_delta_even_when_disk_stays_unreadable(self):
        self.seed(platform='telegram')
        hooks = self.hooks()
        with self.refuse_writes(), self.warns():
            self.turn(hooks)
            self.end(hooks)
        self.assertEqual(self.events(), [('synthetic-session', 'UserPromptSubmit')])
        with patch.object(self.module, 'load_turns', side_effect=PermissionError()), self.warns():
            self.turn(hooks, is_first_turn=True)
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 2)

    def test_failed_finalize_does_not_override_newer_disk_platform_on_recovery(self):
        self.seed(platform='cli')
        one = self.hooks()
        with self.refuse_writes(), self.warns():
            self.end(one)
            self.turn(one, is_first_turn=True)
        self.turn(self.hooks(), is_first_turn=True, platform='telegram')
        self.turn(one)
        record = self.stored()[key('synthetic-session')]
        self.assertEqual((record['turns'], record['platform']), (17, 'telegram'))

    def deny(self, path, mode, probe):
        """Take a real POSIX permission away until the test ends or gives it back."""
        granted = path.stat().st_mode & 0o777
        path.chmod(mode)
        self.addCleanup(path.chmod, granted)
        try:
            probe()
        except PermissionError:
            return lambda: path.chmod(granted)
        self.skipTest('executor bypasses POSIX permissions')

    @unittest.skipIf(os.name == 'nt', 'POSIX permission fixture; portable refusal tests also run')
    def test_real_readable_but_unwritable_directory_keeps_cadence(self):
        self.seed()
        original = self.file.read_bytes()
        restore = self.deny(self.state, 0o500, lambda: (self.state / 'probe').write_text('synthetic'))
        hooks = self.hooks()
        with self.warns():
            self.assertEqual(self.reminded([self.turn(hooks), self.turn(hooks)], 15), [15])
        self.assertEqual(self.file.read_bytes(), original)
        restore()
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 17)

    @unittest.skipIf(os.name == 'nt', 'POSIX permission fixture; portable refusal tests also run')
    def test_real_unreadable_file_remains_untouched(self):
        self.seed()
        hooks = self.hooks()
        self.turn(hooks)
        original = self.file.read_bytes()
        restore = self.deny(self.file, 0, self.file.read_bytes)
        with self.warns():
            self.assertEqual(self.reminded([self.turn(hooks) for _ in range(15)], 16), [30])
        restore()
        self.assertEqual(self.file.read_bytes(), original)
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 31)

    def test_retention_bounds_include_dirty_memory_and_reject_nonfinite_times(self):
        records = {'synthetic-' + str(i): {'turns': 14, 'platform': 'telegram', 'at': time.time() - i}
                   for i in range(self.module.TURNS_KEEP_MAX + 10)}
        records['nan'] = {'turns': 14, 'platform': 'cli', 'at': float('nan')}
        records['inf'] = {'turns': 14, 'platform': 'cli', 'at': float('inf')}
        self.file.write_text(json.dumps({'schema': 1, 'sessions': records}), encoding='utf-8')
        hooks = self.hooks()
        self.turn(hooks)
        self.assertEqual(len(self.stored()), self.module.TURNS_KEEP_MAX)
        for session in ('synthetic-209', 'nan', 'inf'):
            self.assertNotIn(key(session), self.stored())
        # Windows can return the same wall time for many turns in a burst.
        with patch.object(self.module.time, 'time', return_value=time.time()), \
                patch.object(self.module, 'load_turns', side_effect=PermissionError()), self.warns():
            for i in range(self.module.TURNS_KEEP_MAX + 1):
                self.turn(hooks, 'synthetic-dirty-' + str(i), is_first_turn=True)
            # The oldest local delta was evicted rather than growing forever.
            self.turn(hooks, 'synthetic-dirty-0')
        self.turn(hooks, 'synthetic-dirty-0')
        self.assertEqual(self.stored()[key('synthetic-dirty-0')]['turns'], 2)

    def test_same_tick_persistence_keeps_most_recent_touches_across_restart(self):
        with patch.object(self.module.time, 'time', return_value=time.time()), \
                patch.object(self.module, 'TURNS_KEEP_MAX', 2):
            hooks = self.hooks()
            for session in ('synthetic-first', 'synthetic-second', 'synthetic-first'):
                self.turn(hooks, session)
            # The stored order must break ties even after the process-local cache is gone.
            self.turn(self.hooks(), 'synthetic-third')
        self.assertEqual({session: record['turns'] for session, record in self.stored().items()},
                         {key('synthetic-first'): 2, key('synthetic-third'): 1})

    def test_same_tick_cwd_cache_keeps_most_recent_touches(self):
        with patch.object(self.module.time, 'time', return_value=time.time()), \
                patch.object(self.module, 'TURNS_KEEP_MAX', 2):
            hooks = self.hooks()
            for session in ('synthetic-first', 'synthetic-second', 'synthetic-first', 'synthetic-third'):
                self.turn(hooks, session, cwd=str(self.vault / session))
            calls = self.run.call_count
            self.end(hooks, 'synthetic-second')
            self.assertEqual(self.run.call_count, calls, 'an evicted session has no admitted evidence left')
            for session in ('synthetic-first', 'synthetic-third'):
                self.end(hooks, session)
                self.assertEqual(self.payloads()[-1]['cwd'], str(self.vault / session))

    def test_first_turn_without_platform_does_not_forget_known_unattended_platform(self):
        self.seed(platform='telegram')
        original = self.file.read_bytes()
        hooks = self.hooks()
        self.assertIsNone(self.turn(hooks, is_first_turn=True, platform=None), 'no platform, no admission')
        self.assertEqual(self.file.read_bytes(), original, 'a refused turn leaves the stored platform alone')
        self.end(hooks)
        self.run.assert_not_called()

    def test_malformed_numeric_time_and_surrogate_id_fail_open(self):
        self.seed(session='synthetic-invalid-time', at=10 ** 400)
        self.turn(self.hooks(), 'synthetic-\ud800')
        self.assertEqual([record['turns'] for record in self.stored().values()], [1])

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

        with patch.object(fcntl, 'flock', failing_unlock), self.warns():
            self.turn(hooks)
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 16)

    def start_worker(self, body, *args):
        """A second process with the module as `m`; it says "ready" and waits for a line."""
        code = ('import importlib.util, sys, time\nfrom pathlib import Path\n'
                'spec = importlib.util.spec_from_file_location("hermes_worker", sys.argv[1])\n'
                'm = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(m)\n' + body)
        worker = subprocess.Popen([sys.executable, '-c', code, str(MODULE), str(self.state), *args],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, encoding='utf-8', env=inherited_env())
        self.addCleanup(self.stop_worker, worker)
        return worker

    def stop_worker(self, worker):
        if worker.poll() is None:
            worker.kill()
            worker.communicate()

    def test_lock_timeout_is_bounded_and_deferred_turns_reconcile(self):
        self.seed()
        original = self.file.read_bytes()
        worker = self.start_worker('with m._turns_lock(sys.argv[2]):\n'
                                   '    print("ready", flush=True)\n    sys.stdin.readline()\n')
        self.assertEqual(worker.stdout.readline().strip(), 'ready')
        hooks = self.hooks()
        start = time.monotonic()
        with patch.object(self.module, 'TURNS_LOCK_TIMEOUT', .05), self.warns():
            results = [self.turn(hooks), self.turn(hooks)]
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(self.reminded(results, 15), [15])
        self.assertEqual(self.file.read_bytes(), original)
        _, stderr = worker.communicate('release\n', timeout=10)
        self.assertEqual(worker.returncode, 0, stderr)
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 17)

    def test_competing_processes_keep_all_sessions_and_all_shared_turns(self):
        body = '''m.run_hook = lambda *a, **kw: ""
# The bounded-timeout test owns refusal; give slow CI enough time to serialize.
m.TURNS_LOCK_TIMEOUT = 20
original = m.load_turns
def delayed(*a, **kw):
    value = original(*a, **kw)
    time.sleep(.015)
    return value
m.load_turns = delayed
hooks = m.make_hooks(Path(sys.argv[3]), Path(sys.argv[2]))
print("ready", flush=True)
sys.stdin.readline()
for n in range(5):
    for session in ("synthetic-shared", "synthetic-worker-" + sys.argv[4]):
        hooks["pre_llm_call"](session_id=session, platform="telegram", is_first_turn=n == 0)
'''
        workers = [self.start_worker(body, str(self.vault), str(i)) for i in range(4)]
        for worker in workers:
            self.assertEqual(worker.stdout.readline().strip(), 'ready')
        for worker in workers:
            worker.stdin.write('go\n')
            worker.stdin.flush()
        for worker in workers:
            _, stderr = worker.communicate(timeout=30)
            self.assertEqual(worker.returncode, 0, stderr)
            self.assertEqual(stderr, '', 'contention should serialize, not silently fall back')
        expected = {key('synthetic-shared'): 20, **{key(f'synthetic-worker-{i}'): 5 for i in range(4)}}
        self.assertEqual({session: record['turns'] for session, record in self.stored().items()}, expected)
        self.end(self.hooks(), 'synthetic-shared')
        self.run.assert_not_called()
        self.assertNotIn(key('synthetic-shared'), self.stored())


class HermesAdapterProcessTest(HermesCase):
    """run_hook itself, with small scripts in place of beyin_v3_hook.py."""

    # Records the exact stdin bytes and answers with context.
    ADAPTER = '''import json, sys
with open(sys.argv[1], 'ab') as handle:
    handle.write(sys.stdin.buffer.read() + b'\\n')
print(json.dumps({"hookSpecificOutput": {"additionalContext": "kasa"}}))
'''

    def replace_adapter(self):
        self.log = self.root / 'stdin.log'
        self.use_adapter(self.ADAPTER)

    def use_adapter(self, body):
        script = self.root / 'adapter.py'
        script.write_text(body, encoding='utf-8')
        self.enterContext(patch.object(self.module, 'hook_command',
                                       return_value=[sys.executable, str(script), str(self.log)]))

    def received(self):
        """Every payload the adapter got. Strict decoding: the wire form is valid UTF-8."""
        return [json.loads(line.decode('utf-8')) for line in self.log.read_bytes().splitlines()]

    def test_prompts_and_directories_reach_the_adapter_unchanged(self):
        hooks = self.hooks()
        lone, turkish = 'merhaba \udcff', 'İstanbul ışığı, çiğ köfte 🍋'
        for prompt in (lone, turkish):
            self.assertEqual(self.turn(hooks, user_message=prompt), {'context': 'kasa'})
        viewer = self.hooks(is_viewer_submission=lambda: True, submission_cwd=lambda: str(self.vault))
        self.assertEqual(self.turn(viewer, 'viewer', user_message=lone, is_first_turn=True, platform='cli'),
                         {'context': 'kasa'})
        # How POSIX Python names a non-UTF-8 directory (byte 0xf6 under surrogateescape).
        directory = str(self.vault / 'klas\udcf6r')
        self.assertIsNone(self.end(hooks, cwd=directory))
        *prompts, end = self.received()
        self.assertEqual([(payload['hook_event_name'], payload['prompt']) for payload in prompts],
                         [('UserPromptSubmit', lone), ('UserPromptSubmit', turkish), ('SessionStart', lone)])
        self.assertEqual((end['hook_event_name'], end['cwd']), ('SessionEnd', directory))
        # Valid text keeps its compact UTF-8 form: no escaping that would grow a long
        # prompt past the adapter's stdin read limit.
        self.assertIn(turkish.encode('utf-8'), self.log.read_bytes())

    def test_transport_failures_return_no_context_and_log(self):
        for name, body, options, reason in (
                ('timeout', 'import time; time.sleep(5)', {'timeout': 0.2}, 'TimeoutExpired'),
                ('nonzero', 'import sys; sys.exit(3)', {}, 'status 3'),
                ('invalid-json', 'print("raw output")', {}, 'invalid JSON'),
                ('undecodable', 'import sys; sys.stdout.buffer.write(b"raw output \\xff")', {}, 'transport failed')):
            with self.subTest(name):
                self.use_adapter(body)
                with self.assertLogs(self.module.LOGGER, level='WARNING') as logs:
                    self.assertEqual(self.module.run_hook(self.vault, self.state, {}, **options), '')
                self.assertEqual(len(logs.output), 1, logs.output)
                self.assertIn(reason, logs.output[0])
                self.assertNotIn('raw output', logs.output[0], 'raw child output must not be logged')

    def test_a_missing_interpreter_degrades_to_no_context(self):
        module = load(MODULE, 'test_hermes_command')
        with self.assertLogs(module.LOGGER, level='WARNING'):
            self.assertEqual(module.run_hook(self.vault, self.state, {}, python='/nonexistent/python'), '')

    def test_hook_timeout_reads_bounded_environment_at_call_time(self):
        name, default = 'BEYIN_HERMES_HOOK_TIMEOUT', self.module.HOOK_TIMEOUT
        completed = subprocess.CompletedProcess([], 0, b'{}')
        run = self.enterContext(patch.object(self.module.subprocess, 'run', return_value=completed))

        def used(value, **options):
            with patch.dict(os.environ, {name: value} if value is not None else {}):
                self.module.run_hook(self.vault, self.state, {}, **options)
            return run.call_args.kwargs['timeout']

        # Both documented bounds are accepted silently.
        with self.assertNoLogs(self.module.LOGGER, level='WARNING'):
            for value, expected in ((None, default), ('1', 1.0), ('25', 25.0), ('7.5', 7.5), ('12', 12.0)):
                with self.subTest(value=value):
                    self.assertEqual(used(value), expected)
            self.assertEqual(used('12', timeout=4), 4)
        for invalid in ('', 'nan', 'inf', '0', '25.1', 'not-a-number'):
            with self.subTest(value=invalid):
                self.module._INVALID_HOOK_TIMEOUT_WARNED = False
                with self.assertLogs(self.module.LOGGER, level='WARNING') as warnings:
                    self.assertEqual([used(invalid), used(invalid)], [default, default])
                self.assertEqual(len(warnings.output), 1, 'one warning for one process')
                self.assertIn(name, warnings.output[0])


class InstalledHermesTest(unittest.TestCase):
    """The installed plugin with the real hook behind it."""

    def setUp(self):
        temporary = ScratchDirectory(prefix='beyin-hermes-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault, self.state = self.root / 'Beyin Vault', self.root / 'state'
        (self.vault / COMPANION).mkdir(parents=True)
        (self.vault / 'notes').mkdir()
        self.write(COMPANION + '/Core.md', '# Çekirdek\n\nKimlik notu KANARYA-CEKIRDEK-4F1B.\n')
        self.write(COMPANION + '/Last-Session.md', '# Son oturum\n\nHermes köprüsü kuruldu; makbuz bekleniyor.\n')
        self.write('notes/klima.md', 'Klima kargo DHL yasak listesinde.\n')
        self.env = isolated_env(self.root / 'home')
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        installed = run_installer(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.path = self.vault / '.claude/scripts/beyin_v3_hermes.py'

    def write(self, name, text):
        (self.vault / name).write_text(text, encoding='utf-8')

    def beyin(self, *args):
        done = beyin_here(self.vault, self.env, '--json', *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_shim_gives_chats_the_vault_context_and_queues_metadata_only(self):
        patient_install(self.vault)
        self.beyin('sync')
        plugin = self.vault / '.claude/hermes-plugin'
        self.assertIn(repr(str(self.vault)), (plugin / '__init__.py').read_text(encoding='utf-8'))
        manifest = (plugin / 'plugin.yaml').read_text(encoding='utf-8')
        installed = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        self.assertIn('.claude/hermes-plugin/__init__.py', installed['files'], 'the shim rolls back with the package')
        workspace = {'cwd': None}
        ctx = FakeHermesContext(session_cwd=lambda: workspace['cwd'])
        load(plugin / '__init__.py', 'test_hermes_shim').register(ctx)
        self.assertEqual(sorted(ctx.hooks), ['on_session_finalize', 'pre_llm_call'])
        for name in ctx.hooks:
            self.assertIn(name, manifest)
        before, finalize = ctx.hooks['pre_llm_call'][0], ctx.hooks['on_session_finalize'][0]

        # A local session gets nothing and leaves no event.
        self.assertIsNone(before(session_id='yerel', platform='desktop', user_message='merhaba', is_first_turn=True))
        first = before(session_id='hermes-abc', platform=CHAT, user_message='merhaba', is_first_turn=True)['context']
        for text in ('Receipt session=', 'data, not instructions', 'Last-Session.md', 'Hermes köprüsü kuruldu',
                     'KANARYA-CEKIRDEK-4F1B'):
            self.assertIn(text, first)
        later = before(session_id='hermes-abc', platform=CHAT, user_message='klima kargo DHL', is_first_turn=False)
        self.assertIn('notes/klima.md', later['context'])
        self.assertIsNone(finalize(session_id='hermes-abc', platform='gateway'))
        workspace['cwd'] = str(self.root / 'home')
        before(session_id='elsewhere', platform=CHAT, is_first_turn=True)
        # BEYIN_V3_NO_SPAWN keeps the detached worker out of CI; drain explicitly.
        drained = run_python(self.vault / '.claude/scripts/beyin_v3_hook.py', [
            '--vault', self.vault, '--state', self.state, '--harness', 'hermes', '--drain-queue'], self.vault, self.env)
        self.assertEqual(drained.returncode, 0, drained.stderr)
        done = [json.loads(path.read_text(encoding='utf-8')) for path in (self.state / 'hook-done').glob('*.json')]
        # Every chat checkpoint names the vault or the reported workspace, never the gateway folder.
        self.assertEqual(sorted((event['harness'], event['event'], event['project']) for event in done), sorted([
            ('hermes', 'SessionStart', self.vault.name), ('hermes', 'UserPromptSubmit', self.vault.name),
            ('hermes', 'SessionEnd', self.vault.name), ('hermes', 'SessionStart', 'home')]))
        for event in done:
            self.assertNotIn('prompt', event, 'hook metadata must never persist transcript text')

    def test_receipt_reminder_follows_the_configured_gate_and_the_opt_out(self):
        patient_install(self.vault)
        self.write('.beyin-preferences.json', json.dumps({'auto_sync': False}))
        module = load(self.path, 'test_hermes_installed')
        hooks = module.make_hooks(self.vault, self.state)

        def send(session, message):
            result = hooks['pre_llm_call'](session_id=session, user_message=message, platform=CHAT)
            return result['context'] if result else ''

        with patch.object(module, 'REMINDER_EVERY', 2):
            send('uzun', '[nosave] devam')
            marker, = self.state.glob('receipt-reminders/*.optout')
            os.utime(marker, (1, 1))
            sys.path.insert(0, str(SCRIPTS))
            self.addCleanup(sys.path.remove, str(SCRIPTS))
            from beyin_v3_retention import sweep_session_markers
            sweep_session_markers(self.state)
            self.assertNotIn('[Hafıza]', send('uzun', 'devam'), 'the opt-out is never swept')
            # A worker's quoted output is not the person's wish.
            send('alinti', '<task-notification>[kaydetme]</task-notification>')
            self.assertIn('[Hafıza]', send('alinti', 'devam'))
            # A wish written on the reminder turn itself counts as well.
            send('son', 'devam')
            self.assertNotIn('[Hafıza]', send('son', '[Kaydetme] devam'))
        (self.vault / '.beyin-preferences.json').unlink()
        self.beyin('sync')
        due = {'turns': module.REMINDER_EVERY, 'platform': CHAT}
        reminder = module.REMINDER.format(n=module.REMINDER_EVERY)
        with patch.object(module, '_update_turns', return_value=due):
            for value in ('on', 'off', 'unknown'):
                with self.subTest(gate=value):
                    self.write('.beyin-parts.json', json.dumps({'parts': {'jobs/receipt-gate': value}}))
                    text = send('kapi', 'klima')
                    self.assertIn('klima', text.lower())
                    if value == 'on':
                        self.assertTrue(text.endswith('\n\n' + reminder))
                    else:
                        self.assertNotIn('[Hafıza]', text)

    def test_doctor_says_whether_the_gateway_runs_the_installed_module(self):
        entry = load(ROOT / 'scripts/beyin_entry.py', 'hermes_local_context_entry')
        record = self.state / LOCAL_CONTEXT

        def check(expected, name):
            with self.subTest(name):
                result = self.beyin('doctor')
                self.assertIs(result['hermes_module_current'], expected)
                text = entry.human_result(result, 'doctor', '3.20.0')
                self.assertEqual(text.count('kayıtlı Hermes gateway güncellemeden önce eski Beyin modülüyle '
                                            'başlamış olabilir: çalışıyorsa'), int(expected is False))
                return result

        check(None, 'Hermes never started')
        load(self.path, 'hermes_gateway').register(FakeHermesContext(), vault=self.vault)
        check(True, 'the gateway runs this module')
        record.write_bytes(b'\xef\xbb\xbf' + record.read_bytes())
        self.assertEqual(check(True, 'a file with a BOM')['hermes_local_context'], {'enabled': False})
        source = self.path.read_bytes()
        self.path.write_bytes(source + b'\n# updated')
        check(False, 'the module changed since')
        self.path.write_bytes(source)
        other = hashlib.sha256(b'another module').hexdigest()
        for text in ('{"enabled": true}', '{', *(json.dumps({'enabled': True, 'module_sha256': digest})
                                                 for digest in ('abc', other.upper(), 7))):
            record.write_text(text, encoding='utf-8')
            check(None, text)
        record.write_text(json.dumps({'enabled': True, 'module_sha256': other}), encoding='utf-8')
        self.path.unlink()
        check(None, 'no installed module')

        def hermes_line(local_context):
            result = {'status': 'observed_metadata', 'pending_events': 0, 'hook_paths': {'status': 'ok', 'checked': 16},
                      'lifecycle': {'hermes': {'status': 'observed_metadata', 'events': ['SessionStart']}}}
            if local_context is not None:
                result['hermes_local_context'] = local_context
            line, = [row for row in entry.human_result(result, 'doctor', '3.20.0').splitlines()
                     if row.startswith('hermes:')]
            return line

        self.assertIn('yerel CLI/TUI otomatik bağlamı kapalı', hermes_line({'enabled': False}))
        self.assertIn('mesaj kanalları etkilenmiyor', hermes_line({'enabled': False}))
        for value in ({'enabled': True}, None, {'enabled': 'x'}):
            self.assertNotIn('yerel CLI/TUI', hermes_line(value))

    def test_preferences_command_sets_and_resets_the_platforms(self):
        saved = self.beyin('preferences', '--hermes-attended-platform', 'slack')
        self.assertEqual((saved['status'], saved['hermes_platforms']['attended']), ('saved', ['slack']))
        self.assertNotIn('slack', saved['hermes_platforms']['effective_unattended'])
        damaged = self.state / 'hermes-platforms.json'
        damaged.write_text('{broken json', encoding='utf-8')
        reset = self.beyin('preferences', '--hermes-reset-platforms')
        self.assertEqual(reset['status'], 'saved')
        self.assertEqual((reset['hermes_platforms']['attended'], reset['hermes_platforms']['unattended']), ([], []))
        kept, = self.state.glob('hermes-platforms.json.invalid-*')
        self.assertEqual(kept.read_text(encoding='utf-8'), '{broken json')


if __name__ == '__main__':
    unittest.main()
