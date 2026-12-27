"""Switching the agent on and handing a card to it: settings, client choice, popup, worker launch, notifications.

No model, agent CLI, window or desktop notification is started; Tk, Win32 and COM are small stand-ins.
"""
import base64
import contextlib
import ctypes as C
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, call, patch
import uuid

from v3_yakala_ajan_test import AgentFiles, simulated, yakala
from v3_yakala_pano_test import Entry, Label, StringVar


SPAWN_WORKER = yakala._agent_spawn_worker  # the fixture replaces it for its tests


class AgentConfigurationTest(AgentFiles):
    def test_default_is_off_and_reading_settings_does_not_create_state(self):
        self.assertFalse(self.state.exists())
        settings = yakala.agent_settings(self.vault, self.state)
        self.assertEqual(settings['client'], 'kapali')
        self.assertEqual(settings['schema'], 1)
        self.assertEqual(settings['timeout_seconds'], 900)
        self.assertEqual(settings['max_queue'], 32)
        self.assertEqual(settings['max_budget_usd'], 1.0)
        self.assertEqual(settings['extra_args'], [])
        self.assertFalse(self.state.exists())
        self.spawned.assert_not_called()

    def test_opt_in_preserves_existing_capture_settings(self):
        self.state.mkdir()
        path = self.state / yakala.STATE_FILE
        previous = {'enabled': True, 'kisayol': 'CTRL+SHIFT+B', 'inbox': yakala.DEFAULT_INBOX,
                    'future_setting': {'keep': ['this', 7]}}
        path.write_text(json.dumps(previous), encoding='utf-8')
        options = {'timeout_seconds': 120, 'max_queue': 2,
                   'extra_args': ['--model', 'test-model', '--effort', 'low']}
        self.configure('claude', **options)
        current = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual({key: current[key] for key in previous}, previous)
        settings = yakala.agent_settings(self.vault, self.state)
        self.assertEqual({key: settings[key] for key in options}, options)
        self.assertEqual(settings['client'], 'claude')
        self.spawned.assert_not_called()

    def test_turning_off_preserves_cards_and_unrelated_configuration(self):
        self.configure('claude')
        saved, card = self.card()
        before = card['path'].read_bytes()
        yakala.configure_agent(self.vault, self.state, 'kapali')
        self.assertEqual(yakala.agent_settings(self.vault, self.state)['client'], 'kapali')
        self.assertEqual(card['path'].read_bytes(), before)
        self.assertEqual(yakala.pending(self.vault, self.state), 1)

    def test_off_switch_status_and_kaldir_survive_settings_of_a_moved_vault(self):
        # A pinned state travels with a moved vault; its saved settings name the old path.
        self.configure('claude')
        config = json.loads(self.config_path.read_text(encoding='utf-8'))
        config['vault'] = str(Path(self.tmp.name) / 'Eski Konum')
        self.config_path.write_text(json.dumps(config), encoding='utf-8')
        with self.assertRaises(ValueError):
            yakala.configure_agent(self.vault, self.state, 'claude')  # turning on never adopts them
        self.assertIn('gecersiz', yakala.status(self.vault, self.state)['ajan'])  # durum reports it
        yakala.configure_agent(self.vault, self.state, 'kapali')
        self.assertEqual(yakala.agent_settings(self.vault, self.state)['client'], 'kapali')
        self.config_path.write_text('{"client": ', encoding='utf-8')  # damaged by hand or by a sync tool
        self.assertEqual(yakala.uninstall(self.vault, self.state)['status'], 'kaldirildi')
        self.assertEqual(yakala.agent_settings(self.vault, self.state)['client'], 'kapali')

    def test_unknown_or_unsafe_settings_are_refused_before_anything_is_written(self):
        given = Path(self.tmp.name) / 'agent-options.json'
        refused = [
            {'extra_args': ['--dangerously-skip-permissions']},
            {'extra_args': ['--permission-mode', 'bypassPermissions']},
            {'extra_args': ['--dangerously-bypass-approvals-and-sandbox']},
            {'extra_args': ['--sandbox', 'danger-full-access']},
            {'extra_args': ['--allowedTools', 'Bash']},
            {'extra_args': ['--tools', 'Bash']},
            {'extra_args': ['--bare']},
            {'extra_args': '--model safe && echo side-effect'},
            {'command': 'claude -p "{request}"'},
            {'shell': True},
            {'timeout_seconds': 0}, {'timeout_seconds': -1}, {'timeout_seconds': True},
            {'max_queue': 0}, {'max_queue': -1}, {'max_queue': True},
            {'max_budget_usd': -1}, {'max_budget_usd': float('nan')},
            {'extra_args': ['--model']}, {'extra_args': ['--model', '--yolo']},
            {'extra_args': [1, 2]},
            {'ag': 'hepsi'},
            [], None, 'claude', 42,  # not an object at all
        ]
        for values in refused:
            given.write_text(json.dumps(values), encoding='utf-8')
            with self.subTest(values=values), self.assertRaises(ValueError):
                yakala.configure_agent(self.vault, self.state, 'claude', config_file=given)
        self.assertFalse(self.config_path.exists())
        self.configure()
        before = self.config_path.read_bytes()
        with self.assertRaises(ValueError):
            yakala.configure_agent(self.vault, self.state, 'shell')
        self.assertEqual(self.config_path.read_bytes(), before)

    def test_agent_settings_saved_with_a_utf8_bom_are_read(self):
        # Windows PowerShell 5.1 writes the file that YAKALA.md passes to --ayar with a BOM.
        given = Path(self.tmp.name) / 'yakala-ajan.json'
        given.write_bytes(b'\xef\xbb\xbf' + json.dumps({'timeout_seconds': 600}).encode())
        yakala.configure_agent(self.vault, self.state, 'claude', config_file=given)
        saved = self.config_path.read_bytes()
        self.assertFalse(saved.startswith(b'\xef\xbb\xbf'))
        self.config_path.write_bytes(b'\xef\xbb\xbf' + saved)
        settings = yakala.agent_settings(self.vault, self.state)
        self.assertEqual((settings['client'], settings['timeout_seconds']), ('claude', 600))
        self.config_path.write_bytes(b'\xef\xbb\xbf' * 2 + saved)  # a second BOM is still damage
        with self.assertRaises(ValueError):
            yakala.agent_settings(self.vault, self.state)

    def test_the_installed_skill_leaves_every_permission_to_the_user(self):
        skill = ' '.join(yakala.SKILL_MD.split())
        self.assertNotIn('kullanici baska istemedikce `--ajan otomatik` kullanir', skill)
        self.assertIn('yalniz kullanici acikca isterse', skill)
        for flag in ('kendiliginden `--ajan`', '`ajan-gonder`', '`ajan-toplu --gonder --plan`', '`--ses-isle`',
                     '`--tani-servise-gonder`', 'kullanici istemeden bunlari calistirma'):
            self.assertIn(flag, skill)


class AgentAutomaticClientTest(AgentFiles):
    def setUp(self):
        super().setUp()
        self.executable = self.patched('_agent_executable', side_effect=FileNotFoundError)
        no_session = {'CLAUDECODE': '', 'CLAUDE_CODE_ENTRYPOINT': '', 'CODEX_THREAD_ID': '', 'CODEX_HOME': ''}
        for patcher in (patch.dict(os.environ, no_session),
                        patch.object(sys, 'stdin', Mock(isatty=Mock(return_value=False)))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def both_installed(self):
        self.executable.side_effect = None
        self.executable.return_value = ['native-cli']

    @contextlib.contextmanager
    def person(self, *answers):
        """Somebody sits at the terminal and gives these answers."""
        with patch.object(sys.stdin, 'isatty', return_value=True), \
                patch('builtins.input', side_effect=answers) as ask:
            yield ask

    @contextlib.contextmanager
    def setup_run(self):
        with patch.object(yakala, 'install', return_value={'web_clipper_sablonu': 'clipper.json'}) as install, \
                patch.object(yakala, '_agent_window_supported', return_value=True):
            yield install

    def command(self, *argv, terminal=False):
        output = io.StringIO()
        with patch.object(sys, 'stdout', output), patch.object(output, 'isatty', return_value=terminal):
            self.assertEqual(yakala.main(argv, vault=self.vault, state=self.state), 0)
        return output.getvalue()

    def settings(self):
        return yakala.agent_settings(self.vault, self.state)

    def test_session_markers_take_priority_over_installed_clients(self):
        environments = [
            ({'CLAUDECODE': '1'}, 'claude'),
            ({'CLAUDE_CODE_ENTRYPOINT': 'cli'}, 'claude'),
            ({'CODEX_THREAD_ID': str(uuid.uuid4())}, 'codex'),
            ({'CLAUDECODE': '1', 'CODEX_THREAD_ID': str(uuid.uuid4())}, 'claude'),
        ]
        for environment, client in environments:
            with self.subTest(environment=environment), patch.dict(os.environ, environment):
                self.assertEqual(yakala._agent_select_client('otomatik', True), (client, 'kurulum-ajani'))
        self.executable.assert_not_called()

    def test_location_and_empty_session_markers_are_not_session_evidence(self):
        with patch.dict(os.environ, {'CODEX_HOME': str(self.vault), 'CODEX_THREAD_ID': '',
                                     'CLAUDECODE': '0', 'CLAUDE_CODE_ENTRYPOINT': ''}):
            with self.assertRaisesRegex(ValueError, 'Ajan istemcisi bulunamadi'):
                yakala._agent_select_client('otomatik', True)
        self.assertEqual(self.executable.call_args_list, [call('claude'), call('codex')])

    def test_only_installed_client_is_selected_without_launching_it(self):
        for client in ('claude', 'codex'):
            with self.subTest(client=client):
                self.executable.side_effect = ([[client], FileNotFoundError()] if client == 'claude'
                                               else [FileNotFoundError(), [client]])
                self.assertEqual(yakala._agent_select_client('otomatik', True), (client, 'tek-kurulu'))

    def test_both_installed_require_a_terminal_and_non_json_output(self):
        self.both_installed()
        for stdin, as_json in ((None, False), (Mock(isatty=Mock(return_value=False)), False),
                               (Mock(isatty=Mock(return_value=True)), True)):
            with self.subTest(stdin=stdin, as_json=as_json), patch.object(sys, 'stdin', stdin), \
                    patch('builtins.input') as ask:
                with self.assertRaisesRegex(ValueError, '^Iki istemci de kurulu; --ajan claude veya --ajan codex sec[.]$'):
                    yakala._agent_select_client('otomatik', as_json)
                ask.assert_not_called()

    def test_both_installed_ask_for_the_client_at_a_terminal(self):
        self.both_installed()
        for answer, client in (('1', 'claude'), ('2', 'codex'), (' CLAUDE ', 'claude'), ('codex', 'codex')):
            with self.subTest(answer=answer), self.person(answer) as ask:
                self.assertEqual(yakala._agent_select_client('otomatik', False), (client, 'kullanici'))
                self.assertIn('1) claude', ask.call_args.args[0])
                self.assertIn('2) codex', ask.call_args.args[0])

    def test_invalid_or_missing_answer_does_not_pick_a_client(self):
        self.both_installed()
        for answer, message in (('', 'Gecersiz secim'), ('3', 'Gecersiz secim'), (EOFError, 'Istemci secilemedi')):
            with self.subTest(answer=answer), self.person(answer), self.assertRaisesRegex(ValueError, message):
                yakala._agent_select_client('otomatik', False)

    def test_neither_installed_fails_before_install_or_config_write(self):
        with self.setup_run() as install, self.assertRaisesRegex(ValueError, 'Ajan istemcisi bulunamadi'):
            self.command('kur', '--ajan', 'otomatik')
        install.assert_not_called()
        self.assertFalse(self.config_path.exists())

    def test_ambiguous_cli_json_output_preserves_existing_configuration(self):
        self.configure('claude')
        before = self.config_path.read_bytes()
        self.both_installed()
        for argv in (['kur', '--ajan', 'otomatik', '--json'], ['ajan', 'otomatik', '--json']):
            with self.subTest(argv=argv), self.setup_run() as install, self.person() as ask:
                with self.assertRaisesRegex(ValueError, 'Iki istemci de kurulu'):
                    self.command(*argv, terminal=True)
                install.assert_not_called()
                ask.assert_not_called()
                self.assertEqual(self.config_path.read_bytes(), before)

    def test_automatic_agent_command_saves_only_the_concrete_client(self):
        self.executable.side_effect = [FileNotFoundError(), ['codex']]
        result = json.loads(self.command('ajan', 'otomatik', '--ag', 'acik', '--gorunum', 'gizli'))
        self.assertEqual((result['ajan'], result['secim']), ('codex', 'tek-kurulu'))
        config = json.loads(self.config_path.read_text(encoding='utf-8'))
        self.assertEqual((config['client'], config['ag'], config['gorunum']), ('codex', 'acik', 'gizli'))
        self.assertNotIn('otomatik', config.values())
        self.assertNotIn('secim', config)

    def test_setup_view_prompt_uses_the_resolved_client(self):
        with patch.dict(os.environ, {'CLAUDECODE': '1'}), self.setup_run() as install, self.person('2') as ask:
            install.return_value = {'status': 'kuruldu'}
            result = json.loads(self.command('kur', '--ajan', 'otomatik'))
            ask.assert_not_called()  # JSON output asks nothing
            self.assertEqual(result['ajan']['gorunum'], 'gizli')
            install.return_value = {'status': 'kuruldu', 'web_clipper_sablonu': 'clipper.json'}
            output = self.command('kur', '--ajan', 'otomatik', terminal=True)
            ask.assert_called_once()
            self.assertIn('nasil calissin', ask.call_args.args[0])
        self.assertIn('Arka plan ajani: claude', output)
        self.assertIn('Ajan secimi: kurulum-ajani', output)
        self.assertEqual((self.settings()['client'], self.settings()['gorunum']), ('claude', 'pencere'))

    def test_setup_terminal_client_answer_is_saved_and_then_view_is_asked(self):
        self.both_installed()
        with self.setup_run(), self.person('1', '2') as ask:
            output = self.command('kur', '--ajan', 'otomatik', terminal=True)
        self.assertEqual(ask.call_count, 2)
        self.assertIn('hangi istemciyi', ask.call_args_list[0].args[0])
        self.assertIn('nasil calissin', ask.call_args_list[1].args[0])
        self.assertIn('Ajan secimi: kullanici', output)
        self.assertEqual((self.settings()['client'], self.settings()['gorunum']), ('claude', 'pencere'))

    def test_setup_explicit_view_skips_the_prompt_for_both_clients(self):
        for client, session in (('codex', {'CODEX_THREAD_ID': 'test-thread'}), ('claude', {'CLAUDECODE': '1'})):
            with self.subTest(client=client), patch.dict(os.environ, session), self.setup_run(), \
                    self.person() as ask:
                self.command('kur', '--ajan', 'otomatik', '--ajan-gorunum', 'gizli', terminal=True)
                ask.assert_not_called()
                self.assertEqual(self.settings()['client'], client)

    def test_explicit_clients_keep_existing_behavior(self):
        with self.person() as ask:
            for client in ('claude', 'codex', 'kapali'):
                self.assertEqual(yakala._agent_select_client(client, False), (client, None))
                result = json.loads(self.command('ajan', client))
                self.assertEqual(result['ajan'], client)
                self.assertNotIn('secim', result)
            self.executable.assert_not_called()
            ask.assert_not_called()
        self.assertEqual(self.settings()['client'], 'kapali')
        self.spawned.assert_not_called()

    def test_setup_without_agent_stays_off_even_in_an_agent_session(self):
        with patch.dict(os.environ, {'CLAUDECODE': '1'}), self.setup_run(), self.person() as ask, \
                patch.object(yakala, '_agent_select_client') as select:
            self.command('kur', terminal=True)
        select.assert_not_called()
        ask.assert_not_called()
        self.executable.assert_not_called()
        self.assertFalse(self.config_path.exists())
        self.assertEqual(self.settings()['client'], 'kapali')
        self.spawned.assert_not_called()


class AgentLinkedRootTest(AgentFiles):
    """A link ABOVE the vault, state or Downloads folder is the user's choice (macOS /var ->
    /private/var, Windows RUNNER~1, a vault kept under a linked folder); a link BELOW is refused."""

    def setUp(self):
        super().setUp()
        base = Path(self.tmp.name)
        real, self.outside, linked = base / 'gercek klasor', base / 'disari', base / 'bagli klasor'
        real.mkdir()
        self.outside.mkdir()
        try:
            os.symlink(real, linked, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are not available to this account')
        self.vault, self.state, self.downloads = linked / 'Örnek Beyin', linked / 'state', linked / 'İndirilenler'
        self.vault.mkdir()
        self.downloads.mkdir()
        self.patched('default_state', return_value=self.state)
        self.patched('_agent_downloads', return_value=str(self.downloads))

    def test_linked_prefix_above_vault_state_and_downloads_is_accepted(self):
        self.assertEqual(yakala.agent_settings(self.vault, self.state)['client'], 'kapali')
        self.configure(ag='acik')  # a direct file URL the page did not link
        # `beyin.py yakala ajan-devam` passes the state exactly as resolve_state() spelled it.
        job = self.start(self.queued(url='https://example.com/music')[1])
        body = b'ID3\x04\0\0\0\0\0\0a test track'

        def fetch(url, byte_limit, output):
            output.write(body)
            return {'url': url, 'body': None, 'bytes': len(body), 'content_type': 'audio/mpeg',
                    'sha256': hashlib.sha256(body).hexdigest()}

        with patch.object(yakala, '_agent_public_get', side_effect=fetch):
            download = self.tool(job, 'download', url='https://example.com/a.mp3', filename='song.mp3')
        note = self.tool(job, 'write_note', title='Result', content='Verified result')
        self.tool(job, 'complete', status='completed', summary='Saved.', notes=[note['path']], downloads=[download])
        manifest = json.loads((self.job_folder(job) / 'result.json').read_text(encoding='utf-8'))
        published = yakala._agent_publish_downloads(self.vault, self.state, job, manifest)
        self.assertEqual(Path(published[0]['path']).read_bytes(), body)
        self.assertEqual(Path(published[0]['path']).parent, self.downloads.resolve())

    def test_link_below_the_state_root_is_still_refused(self):
        self.configure()
        jobs = self.state / 'yakala' / 'ajan' / 'jobs'
        os.symlink(self.outside, jobs, target_is_directory=True)
        with self.assertRaises(ValueError):
            yakala._agent_jobs(self.vault, self.state)
        saved, _ = self.card()
        with self.assertRaises(ValueError):
            yakala.enqueue_agent(self.vault, self.state, saved['id'], 'Istek')
        self.assertEqual(list(self.outside.iterdir()), [])


class AgentCardStatusTest(AgentFiles):
    def test_end_notification_routes_only_host_paths_and_ignores_model_text(self):
        self.configure()
        _, original, _ = self.queued()
        model_text = 'file:///outside/model.md </toast> $(bad)'
        for status, outcome, reconcile, event in (
                ('completed', 'Ajan/host-result.md', False, 'completed'),
                ('completed', None, False, 'completed'),
                ('approval_required', 'Ajan/host-result.md', False, 'approval'),
                ('failed', 'Ajan/host-result.md', False, 'failed'),
                ('completed', 'Ajan/host-result.md', True, 'approval')):
            with self.subTest(status=status, outcome=outcome, reconcile=reconcile):
                job = dict(original, outcome=outcome, request=model_text)
                with patch.object(yakala, '_agent_update_card', side_effect=ValueError('pending') if reconcile else None), \
                        patch.object(yakala, '_agent_notify') as notify:
                    yakala._agent_end(self.vault, self.state, job, status, model_text)
                target = outcome if event == 'completed' and outcome else job['card_path']
                notify.assert_called_once_with(self.state, job['card_id'], event, target, vault=self.vault)
                self.assertNotIn(model_text, str(notify.call_args))

    def card_with_status(self, status):
        _, card = self.card(text='Kart ' + status)
        yakala.write_card(card['path'], dict(card['meta'], durum=status), card['body'])
        return card

    def test_pending_counts_only_the_manual_capture_queue(self):
        for status in ('bekliyor', 'ajanda', 'onay-bekliyor', 'islendi', 'hata'):
            self.card_with_status(status)
        self.assertEqual(yakala.pending(self.vault, self.state), 1)

    def test_manual_steps_cannot_take_over_an_agent_or_approval_card(self):
        for status in ('ajanda', 'onay-bekliyor'):
            with self.subTest(status=status):
                card = self.card_with_status(status)
                before = card['path'].read_bytes()
                with patch.object(yakala, 'tools', return_value={}), patch.object(yakala, 'extract') as extract:
                    yakala.process(self.vault, [card['id']], retry=True, state=self.state)
                extract.assert_not_called()
                self.assertEqual(card['path'].read_bytes(), before)
                with self.assertRaises(ValueError):
                    yakala.finish(self.vault, card['id'], summary='Yanlışlıkla tamamlandı', state=self.state)
                self.assertEqual(card['path'].read_bytes(), before)

    def test_manual_finish_still_works_for_extracted_cards(self):
        card = self.card_with_status('cikarildi')
        result = yakala.finish(self.vault, card['id'], summary='İnsan denetimli özet', state=self.state)
        self.assertEqual(result['status'], 'islendi')
        self.assertEqual(self.current(card)['meta']['durum'], 'islendi')


class _Widget:
    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return lambda *args, **options: None


class _PopupRoot(_Widget):
    def __init__(self, script):
        self.script, self.bound, self.timers, self.key_results = script, {}, [], {}
        self.alive = True

    def bind(self, sequence, handler, add=None):
        self.bound[sequence] = handler

    def after(self, delay, handler, *args):
        self.timers.append((handler, args))

    def winfo_screenwidth(self):
        return 1440

    def winfo_screenheight(self):
        return 900

    def destroy(self):
        self.alive = False

    def mainloop(self):
        for action, value in self.script:
            if action == 'key':
                # Tk falls back to an unmodified Return binding if a more specific one is absent.
                handler = self.bound.get(value)
                if handler is None and value == '<Control-Return>':
                    handler = self.bound['<Return>']
                self.key_results[value] = handler(None)
            elif action == 'type':
                self.entry.type(value)
        for _ in range(400):
            if not (self.alive and self.timers):
                break
            handler, args = self.timers.pop(0)
            handler(*args)


class _PopupCanvas(_Widget):
    def __init__(self, root, **options):
        self.items = {}
        root.canvas = self

    def _create(self, *coordinates, **options):
        self.items[len(self.items) + 1] = dict(options)
        return len(self.items)

    create_text = create_polygon = create_oval = create_line = create_window = create_image = _create

    def itemconfigure(self, item, **options):
        self.items[item].update(options)


def _host_lock_for_simulated_linux():
    """The popup is simulated as Linux; on a Windows host flock is missing, so a plain lock stands in."""
    if os.name != 'nt':
        return contextlib.nullcontext()
    locks, guard = {}, threading.Lock()

    class HostLock:
        def __init__(self, path):
            with guard:
                self.lock = locks.setdefault(str(path), threading.RLock())

        def __enter__(self):
            self.lock.acquire()
            return self

        def __exit__(self, *_):
            self.lock.release()

    enqueue = yakala.enqueue_agent

    def host_enqueue(*args, **kwargs):
        # Queue files are host files: a simulated Linux would fsync directories Windows refuses to open.
        with patch.object(yakala, 'os', os), patch.object(yakala, 'sys', sys):
            return enqueue(*args, **kwargs)
    stack = contextlib.ExitStack()
    stack.enter_context(patch.object(yakala, '_AgentFileLock', HostLock))
    stack.enter_context(patch.object(yakala, 'enqueue_agent', host_enqueue))
    return stack


class AgentPopupTest(AgentFiles):
    def popup(self, script, context=None):
        root = _PopupRoot(script)
        fake = types.ModuleType('tkinter')
        fake.Tk = lambda: root
        fake.Canvas, fake.Entry, fake.TclError = _PopupCanvas, Entry, RuntimeError
        fake.Label, fake.StringVar = Label, StringVar
        fake.font = types.ModuleType('tkinter.font')
        fake.font.Font = lambda **options: types.SimpleNamespace(measure=lambda text: len(text) * 6)
        with patch.dict(sys.modules, {'tkinter': fake, 'tkinter.font': fake.font}), \
                simulated('posix', 'linux'), \
                patch.dict(os.environ, {'BEYIN_YAKALA_SNAPSHOT': ''}), \
                _host_lock_for_simulated_linux(), \
                patch.object(yakala, '_clipboard', return_value=''), \
                patch.object(yakala, 'clipboard_image', return_value=None), \
                patch.object(yakala, '_window_chrome'), \
                patch.object(yakala, '_font', side_effect=lambda size, weight='normal': ('Segoe UI', size, weight)):
            result = yakala.popup(self.vault, context or {}, state=self.state)
        return result, root

    def test_ctrl_enter_preserves_a_request_without_any_selected_source(self):
        self.configure()
        request = 'Yarınki planım için yeni bir not oluştur.'
        result, root = self.popup([('type', request), ('key', '<Control-Return>')])
        card = self.current(result)
        self.assertEqual(self.stored({'id': card['meta']['ajan_isi']})['request'], request)
        self.assertIn(request, card['body'])
        self.assertEqual(card['meta']['durum'], 'ajanda')
        self.assertEqual(root.key_results['<Control-Return>'], 'break')
        self.spawned.assert_called_once()

    def test_ctrl_enter_on_a_recaptured_finished_card_drops_the_reprocess_hint(self):
        self.configure()
        url = 'https://ornek.com/bitmis-yazi'
        first = yakala.capture(self.vault, url=url, why='ilk neden', state=self.state)
        yakala.finish(self.vault, first['id'], state=self.state)
        result, _root = self.popup([('type', 'Bunu yeniden incele.'), ('key', '<Control-Return>')], {'url': url})
        self.assertEqual((result['status'], result['id']), ('mevcut_karta_eklendi', first['id']))
        self.assertEqual(self.current(first)['meta']['durum'], 'ajanda')
        # The agent took the card: no stale state, no hint to run `isle` on an ajanda card.
        self.assertNotIn('ipucu', result)
        self.assertNotEqual(result.get('durum'), 'islendi')
        self.assertNotIn('yakala isle', yakala.human(result, 'pencere'))

    def texts(self, root):
        return [item.get('text') for item in root.canvas.items.values()]

    def test_ctrl_enter_with_the_agent_off_saves_nothing_and_says_how_to_save(self):
        result, root = self.popup([('type', 'Bu yalnızca yazılan metin.'),
                                   ('key', '<Control-Return>'), ('key', '<Escape>')])
        self.assertEqual(result['status'], 'vazgecildi')
        self.assertEqual(root.key_results['<Control-Return>'], 'break')
        self.assertIn('Ajan kapalı · kaydetmek için Enter', self.texts(root))
        self.assertEqual(yakala.pending(self.vault, self.state), 0)
        self.spawned.assert_not_called()

    def test_escape_blocks_pending_return_events_during_close_animation(self):
        # Tk can deliver another already queued key before the next 10 ms fade timer.
        for client, key in (('kapali', '<Control-Return>'), ('claude', '<Return>'), ('claude', '<Control-Return>')):
            with self.subTest(client=client, key=key):
                yakala.configure_agent(self.vault, self.state, client)
                result, root = self.popup([('type', 'İptal edilen istek.'), ('key', '<Escape>'), ('key', key)])
                self.assertEqual(result['status'], 'vazgecildi')
                self.assertNotIn('Ajan kapalı · kaydetmek için Enter', self.texts(root))
                self.assertEqual(yakala.pending(self.vault, self.state), 0)
                self.assertEqual(root.key_results[key], 'break')
                self.spawned.assert_not_called()


class AgentWorkerLaunchTest(AgentFiles):
    @contextlib.contextmanager
    def launch(self, *system, failure=None):
        started = Mock(return_value=types.SimpleNamespace(pid=1234), side_effect=failure)
        with simulated(*system), \
                patch.object(yakala, 'NO_WINDOW', 0x08000000), \
                patch.object(yakala, '_windows_python', return_value=sys.executable), \
                patch.object(yakala, '_windows_safe_command', side_effect=lambda argv: argv), \
                patch.object(yakala.subprocess, 'Popen', started):
            yield started

    def test_worker_is_detached_from_the_popup_on_every_system(self):
        for system in (('posix', 'linux'), ('nt', 'win32')):
            with self.subTest(system=system), self.launch(*system) as started:
                SPAWN_WORKER(self.vault, self.state)
                argv, = started.call_args.args
                kwargs = started.call_args.kwargs
                self.assertIsInstance(argv, list)
                self.assertTrue(kwargs.get('close_fds'))
                self.assertEqual(kwargs.get('stdin'), subprocess.DEVNULL)
                self.assertNotEqual(kwargs.get('stdout'), subprocess.PIPE)
                self.assertNotEqual(kwargs.get('stderr'), subprocess.PIPE)
                self.assertFalse(kwargs.get('shell', False))
                if system[0] == 'posix':
                    self.assertTrue(kwargs.get('start_new_session'))
                    continue
                flags = kwargs.get('creationflags', 0)
                self.assertEqual(flags & 0x01000000, 0x01000000)  # CREATE_BREAKAWAY_FROM_JOB
                self.assertEqual(flags & 0x08000000, 0x08000000)  # CREATE_NO_WINDOW
                self.assertFalse(flags & (0x00000008 | 0x00000010))  # DETACHED_PROCESS / CREATE_NEW_CONSOLE
                for key in ('TEMP', 'TMP'):
                    target = Path(kwargs['env'][key]).resolve()
                    self.assertTrue(target.is_relative_to(self.state.resolve()), (key, target))

    def test_breakaway_failure_is_not_retried_inside_the_popup_job(self):
        with self.launch('nt', 'win32', failure=OSError('job does not allow breakaway')) as started, \
                self.assertRaises(OSError):
            SPAWN_WORKER(self.vault, self.state)
        started.assert_called_once()


class AgentPlatformTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()  # _agent_register_toast passes the resolved vault

    def file(self, relative, text='fixture'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    @contextlib.contextmanager
    def host(self, platform, registered=True):
        """One simulated system. Yields the stand-ins for subprocess.run and the agent log."""
        with patch.object(sys, 'platform', platform), \
                patch.dict(os.environ, {'SystemRoot': str(self.root / 'Windows')}), \
                patch.object(yakala, '_agent_toast_registered', return_value=registered), \
                patch.object(yakala.subprocess, 'run') as run, patch.object(yakala, '_agent_log') as log:
            yield run, log

    def notify(self, event='completed', *target, card='card-123', **options):
        return yakala._agent_notify(self.root, card, event, *target, **options)

    def test_an_executable_is_one_absolute_native_path(self):
        exe = self.file('Program Files/claude.exe')
        with self.host('win32') as (run, _):
            self.assertEqual(yakala._agent_executable('claude', str(exe)), [str(exe)])
        run.assert_not_called()
        for client, configured in (('claude', 'claude --x'), ('claude', ['claude']), ('claude', ''),
                                   ('claude', 'claude.cmd'), ('claude', 'x\x00y'), ('codex', 'codex & del file')):
            with self.subTest(configured=configured), self.assertRaises(ValueError):
                yakala._agent_executable(client, configured)

    def test_known_npm_shims_are_resolved_without_reading_or_running_them(self):
        packages = 'npm/node_modules/'
        for client, package, sibling, expected in (
                ('claude', '@anthropic-ai/claude-code/cli.js', None, 'which node'),
                ('codex', '@openai/codex/bin/codex.js', 'npm/node.exe', 'sibling node'),
                ('claude', '@anthropic-ai/claude-code/bin/claude.exe', None, 'native')):
            with self.subTest(client=client, expected=expected):
                shim = self.file('npm/' + client + '.cmd', 'THIS MUST NEVER EXECUTE')
                script = self.file(packages + package)
                node = self.file(sibling or 'Node & Stuff/node.exe')
                lookup = {'return_value': str(node)} if expected == 'which node' else {
                    'side_effect': AssertionError('node lookup')}
                with self.host('win32') as (run, _), patch.object(yakala.shutil, 'which', **lookup), \
                        patch.object(Path, 'read_text', side_effect=AssertionError('shim read')):
                    command = [str(script)] if expected == 'native' else [str(node), str(script)]
                    self.assertEqual(yakala._agent_executable(client, str(shim)), command)
                run.assert_not_called()

    def test_unknown_batch_missing_package_and_non_executable_fail_closed(self):
        with self.host('win32'), patch.object(yakala.shutil, 'which', return_value=None):
            for name, error in (('unknown', ValueError), ('claude', FileNotFoundError)):
                with self.subTest(name=name), self.assertRaises(error):
                    yakala._agent_executable('claude', self.file('npm/' + name + '.cmd'))
        with self.host('linux'), patch.object(os, 'access', return_value=False), self.assertRaises(PermissionError):
            yakala._agent_executable('claude', self.file('claude'))

    def test_linux_notification_ignores_relative_path_and_cwd(self):
        relbin = self.root / 'relbin'
        absbin = self.root / 'trusted-bin'
        for folder in (self.root, relbin, absbin):
            folder.mkdir(parents=True, exist_ok=True)
            tool = folder / 'notify-send'
            tool.write_text('#!/bin/sh\n', encoding='utf-8')
            if os.name != 'nt':
                tool.chmod(0o755)
        here = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, here)
        relative = ['', '.', 'relbin']
        for folders in ([], relative):  # without a usable tool the log is the only trace
            with self.subTest(folders=folders), self.host('linux') as (run, log), \
                    patch.dict(os.environ, {'PATH': os.pathsep.join(folders)}):
                self.assertFalse(self.notify('started'))
                run.assert_not_called()
                self.assertIn('notify-send-unavailable', log.call_args.args[2])
        with self.host('linux') as (run, _), \
                patch.dict(os.environ, {'PATH': os.pathsep.join([*relative, str(absbin)])}):
            self.assertTrue(self.notify())
            self.assertEqual(Path(run.call_args.args[0][0]).resolve(), (absbin / 'notify-send').resolve())

    def test_notification_exception_and_log_exception_never_propagate(self):
        with self.host('darwin') as (run, log):
            run.side_effect = subprocess.TimeoutExpired('x', 5)
            log.side_effect = OSError('disk full')
            self.assertFalse(self.notify('started'))

    def test_bad_event_or_id_and_an_unregistered_toast_start_no_command(self):
        with self.host(sys.platform) as (run, _):
            self.assertFalse(self.notify('started', card='../../escape'))
            self.assertFalse(self.notify('secret user request'))
            self.assertFalse(self.notify({'not': 'a string'}))
            run.assert_not_called()
        with self.host('win32', registered=False) as (run, _):
            self.assertFalse(self.notify('started'))
            run.assert_not_called()

    def test_macos_uses_fixed_script_and_separate_arguments(self):
        with self.host('darwin') as (run, _):
            self.assertTrue(self.notify())
            command = run.call_args.args[0]
            self.assertEqual(command[0], '/usr/bin/osascript')
            self.assertIn('on run argv', command[2])
            self.assertNotIn(command[3], command[2])
            self.assertEqual(run.call_args.kwargs['timeout'], 5)

    def windows_notification(self, vault, target, event='completed'):
        self.file('Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
        with self.host('win32') as (run, _):
            self.assertTrue(self.notify(event, target, vault=vault))
        command, options = run.call_args.args[0], run.call_args.kwargs
        self.assertNotIn('shell', options)
        self.assertNotIn('stdin', options)
        self.assertEqual((options['creationflags'], options['timeout']), (0x08000000, 5))
        self.assertNotIn(b'card-123', options['input'])
        return base64.b64decode(command[-1]).decode('utf-16le'), command, json.loads(options['input'])

    def test_windows_uses_registered_identity_static_ps_and_json_stdin(self):
        script, _, data = self.windows_notification(None, None, 'approval')
        self.assertIn(yakala.AGENT_TOAST_AUMID, script)
        self.assertIn('CreateTextNode', script)
        self.assertNotIn(data['title'], script)
        self.assertNotIn('card-123', script)
        # PowerShell 5.1 answers $null for a toast setting it cannot read; that is no refusal.
        self.assertIn("$null -ne $setting -and [string]$setting -ne 'Enabled'", script)

    def test_windows_launch_is_encoded_file_uri_in_stdin_and_xml_attributes(self):
        target = 'Notlar/sonu\u00e7 & #100% +.md'
        path = self.file('vault/' + target)
        script, command, payload = self.windows_notification(self.root / 'vault', target)
        self.assertEqual(payload['launch'], path.resolve().as_uri())
        self.assertTrue(payload['launch'].startswith('file:///'))
        self.assertTrue(payload['launch'].endswith('/Notlar/sonu%C3%A7%20%26%20%23100%25%20%2B.md'))
        self.assertIn('ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())', script)
        self.assertIn("if ($payload.launch) {", script)
        self.assertIn("$xml.DocumentElement.SetAttribute('activationType', 'protocol')", script)
        self.assertIn("$xml.DocumentElement.SetAttribute('launch', [string]$payload.launch)", script)
        self.assertNotIn(payload['launch'], script)
        self.assertNotIn('LoadXml', script)
        other = self.file('vault/other.md')
        _, other_command, other_payload = self.windows_notification(self.root / 'vault', 'other.md')
        self.assertEqual(command, other_command)
        self.assertEqual(other_payload['launch'], other.resolve().as_uri())
        self.assertEqual(set(payload), {'title', 'body', 'launch'})

    def test_windows_bad_target_keeps_notification_without_launch(self):
        self.file('vault/card.md')
        outside = self.file('outside.md')
        for target in ('../outside.md', 'nested/../card.md', str(outside), outside.as_uri(),
                       'C:/outside.md', '//server/share/note.md', 'missing.md',
                       'folder', 'bad\x00.md', {'path': 'card.md'}):
            with self.subTest(target=target):
                *_, payload = self.windows_notification(self.root / 'vault', target)
                self.assertEqual(payload['launch'], '')
        *_, payload = self.windows_notification(None, 'card.md')
        self.assertEqual(payload['launch'], '')

    def test_windows_link_outside_vault_keeps_notification_without_launch(self):
        self.file('vault/card.md')
        outside = self.file('outside.md')
        link = self.root / 'vault/link.md'
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest('Symlink creation is unavailable on this host.')
        *_, payload = self.windows_notification(self.root / 'vault', 'link.md')
        self.assertEqual(payload['launch'], '')

    def test_toast_setup_registers_only_owned_shortcut_and_detects_tampering(self):
        state, vault, link = self.root / 'state', self.root / 'vault', self.root / 'StartMenu' / yakala.AGENT_TOAST_LINK
        vault.mkdir()

        def save(path, target, args, cwd):
            self.assertEqual(cwd, vault)
            self.assertIn('--vault', args)
            self.assertTrue(args.endswith('ajan'))
            path.write_bytes(b'fake link with AUMID')

        with patch.object(sys, 'platform', 'win32'), \
                patch.object(yakala, '_agent_toast_location', return_value=link), \
                patch.object(yakala, '_agent_write_toast_shortcut', side_effect=save):
            self.assertTrue(yakala._agent_register_toast(state, vault))
            self.assertTrue(yakala._agent_toast_registered(state))
            self.assertTrue(yakala._agent_register_toast(state, vault))
            link.write_bytes(b'other user shortcut')
            self.assertFalse(yakala._agent_toast_registered(state))
            self.assertFalse(yakala._agent_register_toast(state, vault))
            self.assertEqual(link.read_bytes(), b'other user shortcut')


class FakeCOM:
    """ctypes vtables exercise ABI indices without loading a Windows DLL."""
    def __init__(self, failure=False):
        self.keep = []
        self.calls = []
        self.failure = failure
        self.handles = {}
        self.CoInitializeEx = self.function(lambda *args: 0)
        self.CoUninitialize = self.function(lambda: self.calls.append(('uninitialize',)))
        self.CoCreateInstance = self.function(self.create)
        self.make('store', 8, {6: (self.setvalue, [C.c_void_p, C.c_void_p]),
                               7: (lambda *args: 0, [])})
        self.make('persist', 9, {6: (self.save, [C.c_wchar_p, C.c_int32])})
        def string_call(name):
            def receive(this, value):
                self.calls.append((name, value))
                return 0
            return receive
        self.make('link', 21, {0: (self.query, [C.c_void_p, C.c_void_p]),
                               7: (string_call('description'), [C.c_wchar_p]),
                               9: (string_call('cwd'), [C.c_wchar_p]),
                               11: (string_call('arguments'), [C.c_wchar_p]),
                               15: (string_call('show'), [C.c_int32]),
                               20: (string_call('target'), [C.c_wchar_p])})

    @staticmethod
    def function(fn):
        class Function:
            def __call__(self, *args):
                return fn(*args)
        return Function()

    def make(self, name, length, methods):
        def release(this):
            self.calls.append(('release', name))
            return 0
        methods[2] = (release, [])
        table = (C.c_void_p * length)()
        for index, (method, params) in methods.items():
            callback = C.CFUNCTYPE(C.c_int32, C.c_void_p, *params)(method)
            self.keep.append(callback)
            table[index] = C.cast(callback, C.c_void_p).value
        interface = (C.c_void_p * 1)(C.addressof(table))
        self.keep.extend((table, interface))
        self.handles[name] = C.addressof(interface)

    def create(self, clsid, outer, context, iid, output):
        C.cast(output, C.POINTER(C.c_void_p))[0] = self.handles['link']
        return 0

    def query(self, this, iid, output):
        identity = uuid.UUID(bytes_le=C.string_at(iid, 16))
        name = 'store' if identity == uuid.UUID('886d8eeb-8cf2-4446-8d02-cdba1dbdcf99') else 'persist'
        C.cast(output, C.POINTER(C.c_void_p))[0] = self.handles[name]
        return 0

    def setvalue(self, this, key, value):
        fmtid = str(uuid.UUID(bytes_le=C.string_at(key, 16)))
        pid = C.c_uint32.from_address(key + 16).value
        vt = C.c_uint16.from_address(value).value
        string = C.wstring_at(C.c_void_p.from_address(value + 8).value)
        self.calls.append(('setvalue', fmtid, pid, vt, string))
        return -2147467259 if self.failure else 0

    def save(self, this, path, remember):
        self.calls.append(('save', path, remember))
        Path(path).write_bytes(b'fake COM link')
        return 0


class AgentCOMTest(unittest.TestCase):
    def test_com_sets_aumid_and_releases_each_interface(self):
        com = FakeCOM()
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(C, 'WinDLL', return_value=com, create=True), \
                patch.object(C, 'WINFUNCTYPE', C.CFUNCTYPE, create=True):
            path = Path(temporary) / 'test.lnk'
            yakala._agent_write_toast_shortcut(path, 'python.exe', 'args', temporary)
            self.assertTrue(path.is_file())
            self.assertIn(('setvalue', '9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3',
                           5, 31, yakala.AGENT_TOAST_AUMID), com.calls)
            self.assertEqual([call for call in com.calls if call[0] == 'release'],
                             [('release', 'persist'), ('release', 'store'), ('release', 'link')])
            self.assertEqual(com.calls[-1], ('uninitialize',))

    def test_com_failure_releases_acquired_interfaces(self):
        com = FakeCOM(failure=True)
        with patch.object(C, 'WinDLL', return_value=com, create=True), \
                patch.object(C, 'WINFUNCTYPE', C.CFUNCTYPE, create=True), self.assertRaises(OSError):
            yakala._agent_write_toast_shortcut('unused.lnk', 'python.exe', 'args', '.')
        self.assertEqual([call for call in com.calls if call[0] == 'release'],
                         [('release', 'store'), ('release', 'link')])
        self.assertEqual(com.calls[-1], ('uninitialize',))


class AgentManualProcessRaceTest(AgentFiles):
    """Manual extraction and background ownership must not erase each other."""

    owner = '8ed4d7b8-01bf-49fb-8d5b-b7e1eebc8ac6'

    def setUp(self):
        super().setUp()
        _, self.source = self.card(text='Original source text', why='Initial reason')
        self.raw_path = self.source['path'].parent / '.ham' / (self.source['id'] + '.md')

    def process(self, extract):
        """One manual run whose extraction is this function. Returns the row of the card."""
        with patch.object(yakala, 'tools', return_value={}), patch.object(yakala, 'extract', side_effect=extract):
            return yakala.process(self.vault, [self.source['id']], state=self.state)['kartlar'][0]

    def existing_raw(self):
        self.raw_path.parent.mkdir(parents=True, exist_ok=True)
        self.raw_path.write_bytes(b'Existing raw source')

    def claim(self):
        meta, body = yakala.read_card(self.source['path'])
        meta.update(durum='ajanda', ajan_isi=self.owner, ajan_asama='sirada')
        yakala.write_card(self.source['path'], meta, body + '\n\n## New reason\nA newer captured request.\n')

    def assert_claimed(self):
        meta, body = yakala.read_card(self.source['path'])
        self.assertEqual((meta['durum'], meta['ajan_isi']), ('ajanda', self.owner))
        self.assertIn('A newer captured request.', body)

    def test_claim_between_target_listing_and_snapshot_is_not_erased(self):
        find = yakala.find_card

        def claim_after_listing(vault, card_id, state=None):
            old_snapshot = find(vault, card_id, state)
            self.claim()
            return old_snapshot

        extract = Mock(return_value=('New extracted text', 'test', None))
        with patch.object(yakala, 'find_card', side_effect=claim_after_listing):
            row = self.process(extract)
        self.assert_claimed()
        self.assertEqual(row['durum'], 'ajanda')
        extract.assert_not_called()
        self.assertFalse(self.raw_path.exists())

    def test_claim_during_extraction_keeps_both_card_and_existing_raw_source(self):
        self.existing_raw()

        def claim_during_extract(*args, **kwargs):
            self.claim()
            return 'A late extraction that may no longer commit', 'test', None

        row = self.process(claim_during_extract)
        self.assert_claimed()
        self.assertEqual(self.raw_path.read_bytes(), b'Existing raw source')
        self.assertEqual(row['durum'], 'hata')
        self.assertIn('degisti', row['not'])

    def test_unchanged_source_commits_and_the_snapshot_keeps_metadata_and_body_for_all_newlines(self):
        original = self.source['path'].read_bytes()
        for newline in (b'\n', b'\r\n', b'\r', b'mixed'):
            with self.subTest(newline=newline):
                encoded = (b''.join(line + (b'\r', b'\r\n', b'\n')[i % 3]
                                    for i, line in enumerate(original.split(b'\n')))
                           if newline == b'mixed' else original.replace(b'\n', newline))
                self.source['path'].write_bytes(encoded)
                before_meta, before_body = yakala.read_card(self.source['path'])

                def extract(_vault, card, *_args):
                    self.assertEqual((card['meta'], card['body']), (before_meta, before_body))
                    return 'Expected extracted text', 'test', None

                row = self.process(extract)
                after, body = yakala.read_card(self.source['path'])
                for field in ('tur', 'baslik', 'visibility', 'kaynak_turu'):
                    self.assertEqual(after[field], before_meta[field])
                self.assertEqual(after['visibility'], 'private')
                self.assertEqual(yakala.read_card(self.raw_path)[0]['visibility'], 'private')
                self.assertIn('Original source text', body)
                self.assertIn('Initial reason', body)
                self.assertEqual((row['durum'], after['durum']), ('cikarildi', 'cikarildi'))
                self.assertIn('Expected extracted text', self.raw_path.read_text(encoding='utf-8'))

    def test_normalization_does_not_hide_a_concurrent_newline_only_edit(self):
        original = self.source['path'].read_bytes()
        for newline, changed_newline in ((b'\n', b'\r'), (b'\r', b'\r\n'), (b'\r\n', b'\n')):
            with self.subTest(newline=newline):
                self.source['path'].write_bytes(original.replace(b'\n', newline))
                changed = original.replace(b'\n', changed_newline)
                self.existing_raw()

                def extract(*_args):
                    self.source['path'].write_bytes(changed)
                    return 'Late extraction', 'test', None

                row = self.process(extract)
                self.assertEqual(row['durum'], 'hata')
                self.assertIn('degisti', row['not'])
                self.assertEqual(self.source['path'].read_bytes(), changed)
                self.assertEqual(self.raw_path.read_bytes(), b'Existing raw source')


if __name__ == '__main__':
    unittest.main()
