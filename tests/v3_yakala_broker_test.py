"""The Windows capture popup behind the hotkey: its process, its pipe, its protocol and its recovery.

The broker runs under the real listener with a modelled popup: no desktop and no child process. The pipe
tests use real OS pipes and children.
"""
import errno
import io
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import types
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env
from v3_yakala_windows_test import (FakeSession, SCRIPTS, WINDOWS, WindowsEyes, listen, start_patches,
                                    wait_until, yakala as y)


# The pipe format of the public 3.12.0 release, copied literally. After `beyin.py update` the
# listener keeps running its 3.12.0 state copy until `yakala kur`, while every warm popup starts
# from the updated vault module; after a rollback it is the other way round.
RELEASED_3_12_0 = {'schema': 3, 'version': 'win-capture-2026.10.13-r2'}
CURRENT_MESSAGE, CURRENT_VALID = y._protocol_message, y._protocol_valid
POPUP_KINDS, LISTENER_KINDS = ('READY', 'ACTIVE', 'DONE', 'ERROR'), ('ACTIVATE', 'FOCUS', 'STOP')


def released_message(kind, instance, **fields):
    return dict(type=kind, instance=instance, schema=RELEASED_3_12_0['schema'],
                version=RELEASED_3_12_0['version'], **fields)


def released_valid(message, instance, kinds):
    return (isinstance(message, dict) and message.get('type') in kinds and message.get('instance') == instance
            and type(message.get('schema')) is int and message['schema'] == RELEASED_3_12_0['schema']
            and message.get('version') == RELEASED_3_12_0['version'])


class PopupModel:
    def __init__(self, test, instance, mode, pid):
        self.test, self.instance, self.mode = test, instance, mode
        self.failed, self.packets = threading.Event(), queue.Queue()
        self.ready_seen = False
        self.eof_queued = False
        self.done_seen = False
        self.exit_seen, self.reader_release = threading.Event(), threading.Event()
        self.sent = []
        self.message = released_message if mode == 'released_3_12_0' else CURRENT_MESSAGE
        self.process = types.SimpleNamespace(pid=pid, returncode=None, stdin=self, stdout=self)
        self.process.poll = self.poll
        self.read_thread = threading.Thread(target=self.read_final, daemon=True)
        self.read_thread.start()
        if mode != 'warm_timeout':
            self.packets.put(self.message('READY', instance, hwnd=111, pid=pid))

    def poll(self):
        if self.process.returncode is not None:
            self.exit_seen.set()
        return self.process.returncode

    def read_final(self):
        if self.mode not in ('exit_delayed_done', 'exit_stuck_reader'):
            return
        # The reader cannot queue DONE until the broker has observed process exit.
        if not self.exit_seen.wait(5):
            return
        if self.mode == 'exit_stuck_reader':
            self.reader_release.wait(10)
        else:
            time.sleep(0.02)
            self.packets.put(self.message('DONE', self.instance, capture_id=self.capture_id))
        self.failed.set()  # reader EOF, after its final packet has been queued

    def receive(self):
        try:
            message = self.packets.get_nowait()
        except queue.Empty:
            if (self.mode in ('eof_delayed_done', 'eof_delayed_active_done')
                    and hasattr(self, 'capture_id') and not self.eof_queued):
                # The reader queues its final packets after receive() saw an empty queue,
                # then publishes EOF before the broker checks the failed flag.
                self.eof_queued = True
                if self.mode == 'eof_delayed_active_done':
                    self.packets.put(self.message('ACTIVE', self.instance, capture_id=self.capture_id))
                self.packets.put(self.message('DONE', self.instance, capture_id=self.capture_id))
                self.failed.set()
            return None
        if message['type'] == 'READY':
            self.ready_seen = True
        if self.mode == 'exit_ready' and message['type'] == 'READY':
            self.process.returncode = 1
        if self.mode in ('exit_active', 'exit_delayed_done', 'exit_stuck_reader') and message['type'] == 'ACTIVE':
            self.process.returncode = 1
        if message['type'] == 'DONE':
            self.done_seen = True
            if self.mode in ('eof_delayed_done', 'eof_delayed_active_done'):
                self.process.returncode = 0
        return message

    def send(self, message):
        self.sent.append(message)
        if message['type'] == 'ACTIVATE':
            self.capture_id = message['capture_id']
            if self.mode not in ('activation_timeout', 'eof_delayed_active_done'):
                self.packets.put(self.message('ACTIVE', self.instance, capture_id=message['capture_id']))
        if message['type'] == 'STOP':
            self.process.returncode = 0
        return True

    def close(self):
        if self.test.fail_cleanup:
            raise subprocess.TimeoutExpired('fake-popup', 2)
        if self.test.reap_gate and self is self.test.owners[0]:
            self.test.reaping.set()
            if not self.test.reap_gate.wait(5):
                raise subprocess.TimeoutExpired('fake-popup', 5)
        self.process.returncode = 0
        self.test.events.append(('reaped', self.process.pid))

    def finish(self, timeout=0):
        pass


class BrokerRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='yakala-broker-test-')
        self.addCleanup(self.tmp.cleanup)
        self.vault, self.state = Path(self.tmp.name) / 'vault', Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.session = FakeSession()
        self.owners, self.brokers, self.events, self.overlaps = [], [], [], []
        self.modes = []
        self.fail_cleanup, self.reap_gate = False, None
        self.reaping = threading.Event()
        self.listener = None
        broker_class = self.broker_class = y._WindowsPopupBroker

        def make_broker(*args, **kwargs):
            broker = broker_class(*args, validate_window=lambda hwnd, pid: hwnd == 111, **kwargs)
            self.brokers.append(broker)
            return broker

        self.session.install(self)
        start_patches(self, patch.object(y, '_clipboard_sequence', return_value=10),
                      patch.object(y, 'windows_context', return_value={'schema': 2, 'hwnd': 42}),
                      patch.object(y, '_OwnedProcess', side_effect=self.spawn),
                      patch.object(y, '_JsonPipe', side_effect=lambda reader, writer: reader),
                      patch.object(broker_class, 'WARM_TIMEOUT', 0.08),
                      patch.object(broker_class, 'ACTIVE_TIMEOUT', 0.08),
                      patch.object(broker_class, 'RETRY_DELAY', 0.02),
                      patch.object(y, '_WindowsPopupBroker', side_effect=make_broker))
        self.addCleanup(self.stop)

    def spawn(self, command, **options):
        alive = [owner.process.pid for owner in self.owners if owner.process.poll() is None]
        if alive:
            self.overlaps.append(alive)
            raise AssertionError('replacement spawned before the previous owner died')
        mode = self.modes.pop(0) if self.modes else 'normal'
        instance = command[command.index('--instance') + 1]
        owner = PopupModel(self, instance, mode, 100 + len(self.owners))
        self.events.append(('spawn', owner.process.pid))
        self.owners.append(owner)
        return owner

    def start(self, *modes):
        self.modes = list(modes)
        self.listener, self.result = listen(self.vault, 'ctrl+alt+b', self.state)
        self.assertTrue(wait_until(lambda: bool(self.brokers), 5))
        return self.brokers[0]

    def stop(self):
        if self.reap_gate:
            self.reap_gate.set()
        for owner in self.owners:
            owner.reader_release.set()
        if self.listener:
            y._windows_stop_listener(self.vault, timeout=5)
            self.listener.join(5)
            self.assertFalse(self.listener.is_alive())
        # A cleanup-failure test deliberately retains ownership until its assertion.
        self.fail_cleanup = False
        for broker in self.brokers:
            if not broker.thread.is_alive():
                broker._drop()

    def log(self):
        try:
            return (self.state / 'yakala/dinleyici.log').read_text(encoding='utf-8')
        except OSError:
            return ''

    def ready(self):
        handle = self.session.OpenEventW(0, False, y._windows_ready_event(self.vault))
        if not handle:
            return False
        try:
            return self.session.WaitForSingleObject(handle, 0) == 0
        finally:
            self.session.CloseHandle(handle)

    def assert_recovered(self, count=2):
        self.assertTrue(wait_until(lambda: len(self.owners) == count and self.owners[-1].ready_seen
                                   and self.ready(), 5), self.log())
        self.assertTrue(self.listener.is_alive())
        self.assertIsNone(self.brokers[0].error)
        self.assertEqual(list(self.session.hotkeys), [(0x4003, ord('B'))])
        self.assertEqual(self.overlaps, [])
        self.assertLess(self.events.index(('reaped', 100)), self.events.index(('spawn', 101)))

    def press(self):
        self.session.press(0x4003, ord('B'))

    def assert_uncounted(self, owner):
        """The capture ended with DONE: nothing is replayed, and no failure is counted or reported."""
        self.assertTrue(owner.done_seen)
        self.assertEqual(sum(m['type'] == 'ACTIVATE' for m in owner.sent), 1)
        self.assertEqual(self.owners[-1].sent, [])
        self.assertNotIn('gecici hata', self.log())
        self.assertNotIn('sonucu bilinmiyor', self.log())

    def test_one_warm_timeout_keeps_listener_and_rewarms(self):
        self.start('warm_timeout', 'normal')
        self.assert_recovered()
        self.assertIn('asama: warming', self.log())
        self.assertIn('1/3 gecici hata', self.log())
        self.press()
        self.assertTrue(wait_until(lambda: any(m['type'] == 'ACTIVATE' for m in self.owners[1].sent), 5))

    def test_activation_timeout_does_not_replay_capture_and_next_key_works(self):
        self.start('activation_timeout', 'normal')
        self.press()
        self.assert_recovered()
        self.assertEqual(self.owners[1].sent, [])
        self.assertIn('DONE olmadan', self.log())
        self.assertIn('asama: activating', self.log())
        self.press()
        self.assertTrue(wait_until(lambda: bool(self.owners[1].sent), 5))
        before, after = self.owners[0].sent[0], self.owners[1].sent[0]
        self.assertEqual((before['type'], after['type']), ('ACTIVATE', 'ACTIVATE'))
        self.assertNotEqual(before['capture_id'], after['capture_id'])
        self.assertNotEqual(before['instance'], after['instance'])
        self.assertEqual(sum(m['type'] == 'ACTIVATE' for m in self.owners[0].sent), 1)

    def test_unexpected_warm_exit_keeps_listener_and_rewarms(self):
        self.start('exit_ready', 'normal')
        self.assert_recovered()
        self.assertIn('beklenmedik bicimde kapandi', self.log())

    def test_active_exit_without_done_does_not_replay_capture(self):
        self.start('exit_active', 'normal')
        self.press()
        self.assert_recovered()
        self.assertEqual(self.owners[1].sent, [])
        self.assertIn('DONE olmadan kapandi', self.log())

    def test_delayed_done_after_exit_rewarms_without_counting_failures(self):
        self.start('exit_delayed_done', 'exit_delayed_done', 'exit_delayed_done', 'normal')
        for count in range(2, 5):
            self.press()
            self.assert_recovered(count=count)
            previous = self.owners[count - 2]
            self.assertTrue(previous.exit_seen.is_set())
            self.assertFalse(previous.read_thread.is_alive())
            self.assert_uncounted(previous)

    def test_final_packets_queued_during_eof_check_preserve_capture_phase(self):
        self.start('eof_delayed_done', 'eof_delayed_active_done', 'normal')
        for count in (2, 3):
            self.press()
            self.assert_recovered(count=count)
            self.assertTrue(self.owners[count - 2].eof_queued)
            self.assert_uncounted(self.owners[count - 2])

    def test_final_packets_at_activation_deadline_are_drained_before_recovery(self):
        # Expire the handshake before the first receive after ACTIVATE, without
        # relying on scheduling delays. That receive queues ACTIVE/DONE and EOF.
        with patch.object(self.broker_class, 'ACTIVE_TIMEOUT', 0):
            self.start('eof_delayed_active_done', 'normal')
            self.press()
            self.assert_recovered()
        self.assertTrue(self.owners[0].eof_queued)
        self.assert_uncounted(self.owners[0])

    def test_stuck_reader_after_exit_has_bounded_wait_and_does_not_replay_capture(self):
        self.start('exit_stuck_reader', 'normal')
        self.press()
        self.assert_recovered()
        self.assertTrue(self.owners[0].read_thread.is_alive())
        self.assertFalse(self.owners[0].done_seen)
        self.assertEqual(self.owners[1].sent, [])
        self.assertIn('DONE olmadan kapandi', self.log())
        self.assertIn('1/3 gecici hata', self.log())

    def test_third_recent_failure_wakes_listener_and_releases_hotkey(self):
        broker = self.start('warm_timeout', 'exit_ready', 'warm_timeout')
        self.listener.join(5)
        self.assertFalse(self.listener.is_alive())
        self.assertIn('3/3 gecici hata', broker.error)
        self.assertEqual(self.result['code'], broker.error)
        self.assertIn('yakala kur', self.log())
        self.assertEqual(self.session.hotkeys, {})
        self.assertFalse(y._windows_listener_running(self.vault))
        self.assertEqual(len(self.owners), 3)
        self.assertTrue(all(owner.process.poll() is not None for owner in self.owners))
        self.assertEqual(self.overlaps, [])

    def test_old_failures_expire_from_the_window(self):
        # Backoff exceeds this test's short window; production uses 120 seconds.
        with patch.object(self.broker_class, 'FAILURE_WINDOW', 0.05), \
                patch.object(self.broker_class, 'RETRY_DELAY', 0.08):
            self.start('warm_timeout', 'warm_timeout', 'warm_timeout', 'normal')
            self.assert_recovered(count=4)

    def test_no_replacement_until_old_process_is_reaped(self):
        self.reap_gate = threading.Event()
        self.start('warm_timeout', 'normal')
        self.assertTrue(self.reaping.wait(5))
        self.assertFalse(wait_until(lambda: len(self.owners) > 1, 0.1))
        self.assertEqual(len(self.owners), 1)
        self.assertIsNone(self.owners[0].process.poll())
        self.assertTrue(self.listener.is_alive())
        self.reap_gate.set()
        self.assert_recovered()

    def test_cleanup_failure_is_terminal_and_keeps_ownership(self):
        self.fail_cleanup = True
        broker = self.start('warm_timeout')
        self.listener.join(5)
        self.assertFalse(self.listener.is_alive())
        self.assertEqual(broker.error, 'TimeoutExpired')
        self.assertIs(broker.owned, self.owners[0])
        self.assertEqual(len(self.owners), 1)
        self.assertEqual(self.overlaps, [])
        self.assertEqual(self.session.hotkeys, {})

    def test_stop_interrupts_backoff_without_spawning_again(self):
        with patch.object(self.broker_class, 'RETRY_DELAY', 30):
            self.start('warm_timeout')
            self.assertTrue(wait_until(lambda: 'yeniden isitilacak' in self.log(), 5))
            self.stop()
        self.assertEqual(self.result, {'code': 0})
        self.assertEqual(len(self.owners), 1)

    def capture_round_trip(self):
        """One key press, ACTIVE, DONE and exit, then the listener warms the next popup."""
        # READY accepted: the listener signals ready instead of giving the hotkey back.
        self.assertTrue(wait_until(lambda: bool(self.owners) and self.owners[0].ready_seen and self.ready(), 5),
                        self.log())
        self.assertEqual(list(self.session.hotkeys), [(0x4003, ord('B'))])
        self.press()
        self.assertTrue(wait_until(lambda: any(m['type'] == 'ACTIVATE' for m in self.owners[0].sent), 5),
                        self.log())
        first = self.owners[0]
        first.packets.put(first.message('DONE', first.instance, capture_id=first.capture_id))
        first.process.returncode = 0  # a real popup exits right after DONE
        self.assert_recovered()
        self.assertTrue(first.done_seen)
        self.assertNotIn('uyusmazligi', self.log())
        self.assertNotIn('gecici hata', self.log())
        return first

    def test_listener_from_the_3_12_0_release_keeps_working_with_this_popup(self):
        # Update direction: old listener (state copy), popup from this module.
        with patch.object(y, '_protocol_message', released_message), \
                patch.object(y, '_protocol_valid', released_valid):
            self.start('normal', 'normal')
            first = self.capture_round_trip()
        self.assertTrue(first.sent)
        for message in first.sent:
            self.assertTrue(CURRENT_VALID(message, first.instance, LISTENER_KINDS), message)

    def test_this_listener_keeps_working_with_a_popup_from_the_3_12_0_release(self):
        # Rollback direction: listener copy refreshed by `kur`, vault module restored to 3.12.0.
        self.start('released_3_12_0', 'released_3_12_0')
        first = self.capture_round_trip()
        self.assertTrue(first.sent)
        for message in first.sent:
            self.assertTrue(released_valid(message, first.instance, LISTENER_KINDS), message)


class ProtocolCompatibilityTest(unittest.TestCase):
    def test_every_message_kind_matches_the_3_12_0_wire_format(self):
        instance = 'a' * 32
        for kind in POPUP_KINDS + LISTENER_KINDS:
            with self.subTest(kind=kind):
                ours = y._protocol_message(kind, instance, capture_id='b' * 32)
                self.assertTrue(released_valid(ours, instance, (kind,)), ours)
                self.assertTrue(y._protocol_valid(released_message(kind, instance), instance, (kind,)))


class LegacyListenerWindowTest(unittest.TestCase):
    """After an update the running listener is still the old state copy until `yakala kur`, but it
    starts the vault's new module with `--hazir` and no `--instance`, then writes one context line."""

    def test_protocol_only_with_an_instance(self):
        with patch.object(y.os, 'name', 'nt'), \
                patch.object(y, '_windows_warm_popup', return_value={'status': 'protokol'}) as new, \
                patch.object(y, '_context_line_popup', return_value={'status': 'satir'}) as old:
            self.assertEqual(y.warm_popup('v', 's', 'a' * 32), {'status': 'protokol'})
            self.assertEqual(y.warm_popup('v', 's'), {'status': 'satir'})
        new.assert_called_once_with('v', 's', 'a' * 32)
        old.assert_called_once_with('v', 's')

    def test_a_legacy_context_line_is_not_a_protocol_message(self):
        # What a 3.10 listener writes: without the line path, the new window aborts on it and no popup opens.
        legacy = {'uygulama': 'chrome', 'pencere': 'Sayfa - Google Chrome', 'url': 'https://example.com/'}
        self.assertFalse(y._protocol_valid(legacy, 'a' * 32, ('ACTIVATE', 'FOCUS', 'STOP')))


class JsonPipeDirectTest(unittest.TestCase):
    def test_real_pipe_eof_is_terminal(self):
        fd, write = os.pipe()
        reader = os.fdopen(fd, 'rb')
        os.close(write)
        pipe = y._JsonPipe(reader, io.BytesIO())
        self.addCleanup(pipe.finish)
        self.assertTrue(pipe.failed.wait(1))
        pipe.read_thread.join(1)
        self.assertFalse(pipe.read_thread.is_alive())

    def test_only_transient_errors_are_retried_with_a_bound(self):
        for code, expected in ((errno.EAGAIN, 4), (errno.EINTR, 4), (errno.EIO, 1)):
            with self.subTest(code=code):
                class Reader(io.BytesIO):
                    calls = 0
                    def readline(self, limit):
                        self.calls += 1
                        raise OSError(code, 'read failed')
                reader = Reader()
                pipe = y._JsonPipe(reader, io.BytesIO())
                try:
                    self.assertTrue(pipe.failed.wait(1))
                    self.assertEqual(reader.calls, expected)
                finally:
                    pipe.finish()

    def test_transient_error_recovers_before_eof(self):
        class Reader(io.BytesIO):
            calls = 0
            def readline(self, limit):
                self.calls += 1
                if self.calls == 1:
                    raise OSError(errno.EINTR, 'interrupted')
                return super().readline(limit)
        pipe = y._JsonPipe(Reader(b'{"type":"READY"}\n'), io.BytesIO())
        self.addCleanup(pipe.finish)
        self.assertTrue(pipe.failed.wait(1))
        self.assertEqual(pipe.receive(), {'type': 'READY'})

    def test_malformed_message_is_terminal(self):
        pipe = y._JsonPipe(io.BytesIO(b'invalid\n{"type":"READY"}\n'), io.BytesIO())
        self.addCleanup(pipe.finish)
        self.assertTrue(pipe.failed.wait(1))
        self.assertIsNone(pipe.receive())


# A child on the far side of the Windows popup protocol: the real _JsonPipe on its own stdio.
PIPE_CHILD = textwrap.dedent('''
    import sys, time
    sys.path.insert(0, sys.argv[1])
    import beyin_v3_yakala as yakala
    pipe = yakala._JsonPipe(sys.stdin.buffer, sys.stdout.buffer)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not pipe.failed.is_set():
        message = pipe.receive()
        if message is not None:
            pipe.send({'type': 'ECHO', 'got': message})
        time.sleep(0.01)
    pipe.finish()
    sys.exit(0 if pipe.failed.is_set() else 5)
''')

SLOW_WRITER = textwrap.dedent('''
    import sys, time
    out = sys.stdout.buffer
    time.sleep(0.1)  # a slow start, as a popup that is still building its window
    out.write(b'{"type":"REA'); out.flush()
    time.sleep(0.1)  # half a packet waits in the pipe
    out.write(b'DY","n":1}\\n{"type":"ACTIVE","n":2}\\n'); out.flush()
    line = sys.stdin.buffer.readline()
    out.write(line); out.flush()
''')


class RealPipeTest(unittest.TestCase):
    """Delays and split packets on a real OS pipe (anonymous pipes from the job-assigned spawn
    on Windows) are waited for; only the end of the stream ends the channel."""

    def spawn(self, code, *args):
        owned = y._OwnedProcess([sys.executable, '-c', code, *args], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=inherited_env())
        self.addCleanup(owned.close)
        for stream in (owned.process.stdin, owned.process.stdout):
            self.addCleanup(stream.close)
        return owned.process

    def test_slow_and_split_packets_do_not_drop_the_pipe(self):
        child = self.spawn(SLOW_WRITER)
        pipe = y._JsonPipe(child.stdout, child.stdin)
        self.addCleanup(pipe.finish, 0)
        received, deadline = [], time.monotonic() + 10
        while len(received) < 2 and time.monotonic() < deadline:
            message = pipe.receive()
            if message is None:
                self.assertFalse(pipe.failed.is_set(), received)  # waiting is not a disconnect
                time.sleep(0.01)
            else:
                received.append(message)
        self.assertEqual(received, [{'type': 'READY', 'n': 1}, {'type': 'ACTIVE', 'n': 2}])
        self.assertFalse(pipe.failed.is_set())
        self.assertTrue(pipe.send({'type': 'ACTIVATE', 'n': 3}))
        deadline = time.monotonic() + 10
        echoed = None
        while echoed is None and time.monotonic() < deadline:
            echoed = pipe.receive()
            time.sleep(0.01)
        self.assertEqual(echoed, {'type': 'ACTIVATE', 'n': 3})
        child.wait(timeout=10)
        self.assertTrue(pipe.failed.wait(5))  # the real end of the stream is terminal

    def test_popup_side_pipe_waits_for_split_parent_packets(self):
        child = self.spawn(PIPE_CHILD, str(SCRIPTS))
        writer = child.stdin
        for part in (b'{"type":"ACT', b'IVATE","capture_id":"', b'ab"}\n'):
            writer.write(part)
            writer.flush()
            time.sleep(0.1)
        lines = []
        reader = threading.Thread(target=lambda: lines.append(child.stdout.readline()), daemon=True)
        reader.start()
        reader.join(10)
        self.assertEqual([json.loads(line) for line in lines],
                         [{'type': 'ECHO', 'got': {'type': 'ACTIVATE', 'capture_id': 'ab'}}])
        self.assertIsNone(child.poll())  # still connected after the slow packet
        writer.close()  # parent gone: the child's reader sees EOF and the popup ends
        self.assertEqual(child.wait(timeout=10), 0)


class WindowsVenvCommandTest(unittest.TestCase):
    """A Windows venv's python.exe is a redirector that starts the base interpreter as its own child, but
    the broker accepts READY only from the process it started: every helper starts the base interpreter
    itself, with __PYVENV_LAUNCHER__ naming the venv, as multiprocessing does (bpo-35797)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='yakala-venv-test-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.venv, self.base = root / 'venv/Scripts', root / 'base'
        self.venv.mkdir(parents=True)
        self.base.mkdir()
        (root / 'venv/pyvenv.cfg').write_text('home = %s\n' % self.base, encoding='utf-8')
        for folder in (self.venv, self.base):
            for name in ('python.exe', 'pythonw.exe'):
                (folder / name).write_bytes(b'')
        self.spawned = []

    def capture(self, command, **options):
        self.spawned.append((list(command), dict(options.get('env') or {})))
        raise OSError('captured')

    def use_sys(self, platform='win32', executable=None, base=None, in_venv=True):
        start_patches(self, patch.object(y, 'sys', WindowsEyes(
            sys, platform=platform, executable=str(executable or self.venv / 'pythonw.exe'),
            _base_executable=str(base or self.base / 'pythonw.exe'),
            prefix=str(self.venv.parent if in_venv else self.base), base_prefix=str(self.base))))

    def listener_spawn(self):
        """Run the real listener until its first warm popup is started; return (command, env)."""
        FakeSession().install(self)
        start_patches(self, patch.object(y, '_clipboard_sequence', return_value=10),
                      patch.object(y, '_OwnedProcess', side_effect=self.capture))
        thread, _result = listen(self.vault, 'ctrl+alt+b', self.state)
        try:
            self.assertTrue(wait_until(lambda: bool(self.spawned), 10))
        finally:
            if thread.is_alive():
                y._windows_stop_listener(self.vault, timeout=5)
            thread.join(10)
        self.assertFalse(thread.is_alive())
        command, env = self.spawned[0]
        self.assertEqual(command[2:5], ['pencere', '--vault', str(self.vault.resolve())])
        self.assertIn('--hazir', command)
        return command, env

    def test_listener_starts_the_base_interpreter_with_the_venv_named(self):
        self.use_sys()
        command, env = self.listener_spawn()
        self.assertEqual(command[0], str(self.base / 'python.exe'))
        self.assertEqual(env.get('__PYVENV_LAUNCHER__'), str(self.venv / 'python.exe'))
        # The broker's own variables survive next to the venv marker.
        self.assertEqual(env.get('PYTHONIOENCODING'), 'utf-8')
        self.assertTrue(env.get('TMP'))

    def test_reader_starts_the_base_interpreter_with_the_venv_named(self):
        self.use_sys()
        with patch.object(y, '_OwnedProcess', side_effect=self.capture):
            self.assertEqual(y._windows_read('clipboard', {}, 1.0), {'error': 'reader-failed'})
        command, env = self.spawned[0]
        self.assertEqual(command[0], str(self.base / 'python.exe'))
        self.assertEqual(command[2:], ['_win-read', 'clipboard'])
        self.assertEqual(env.get('__PYVENV_LAUNCHER__'), str(self.venv / 'python.exe'))
        self.assertEqual(env.get('PYTHONIOENCODING'), 'utf-8')

    def test_plain_install_keeps_its_own_interpreter(self):
        self.use_sys(executable=self.base / 'pythonw.exe', base=self.base / 'pythonw.exe', in_venv=False)
        command, env = self.listener_spawn()
        self.assertEqual(command[0], str(self.base / 'python.exe'))
        self.assertEqual(env.get('__PYVENV_LAUNCHER__'), os.environ.get('__PYVENV_LAUNCHER__'))

    def test_outside_a_venv_a_different_base_path_is_not_followed(self):
        # A packaged install can report another _base_executable without being a venv.
        self.use_sys(in_venv=False)
        self.assertEqual(y._windows_python(), str(self.venv / 'python.exe'))

    def test_missing_base_interpreter_falls_back_to_the_venv(self):
        for name in ('python.exe', 'pythonw.exe'):
            (self.base / name).unlink()
        self.use_sys()
        command, env = self.listener_spawn()
        self.assertEqual(command[0], str(self.venv / 'python.exe'))
        self.assertEqual(env.get('__PYVENV_LAUNCHER__'), os.environ.get('__PYVENV_LAUNCHER__'))

    def test_other_platforms_are_unchanged(self):
        # A POSIX venv interpreter is a link, not a redirector: nothing to bypass.
        self.use_sys(platform='linux', executable=self.venv / 'python.exe', base=self.base / 'python.exe')
        self.assertEqual(y._windows_python(), str(self.venv / 'python.exe'))
        with patch.object(y, '_OwnedProcess', side_effect=self.capture):
            y._windows_read('clipboard', {}, 1.0)
        self.assertEqual(self.spawned[0][1].get('__PYVENV_LAUNCHER__'), os.environ.get('__PYVENV_LAUNCHER__'))


POPUP = '''
import json, os, sys
instance = sys.argv[sys.argv.index('--instance') + 1]
with open(os.environ['YAKALA_VENV_TEST_OUT'], 'w', encoding='utf-8') as out:
    json.dump({'pid': os.getpid(), 'prefix': sys.prefix}, out)
message = dict(type='READY', instance=instance, schema=%d, version=%r, hwnd=4242, pid=os.getpid())
sys.stdout.buffer.write(json.dumps(message).encode() + b'\\n')
sys.stdout.buffer.flush()
sys.stdin.buffer.readline()
'''

DRIVER = '''
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
popup = sys.argv[2]
events, logs = {'ready': False, 'failure': False}, []
broker = y._WindowsPopupBroker(lambda *extra: [y._windows_python(), popup, *extra], grant=lambda pid: True,
                               log=logs.append, validate_window=lambda hwnd, pid: True,
                               on_ready=lambda: events.__setitem__('ready', True),
                               on_failure=lambda: events.__setitem__('failure', True))
end = time.monotonic() + 60
while time.monotonic() < end and not (events['ready'] or events['failure'] or broker.error):
    time.sleep(0.05)
started = broker.owned.process.pid if broker.owned else None
error = broker.error
broker.close()
print(json.dumps({'events': events, 'error': error, 'logs': logs, 'started': started,
                  'prefix': sys.prefix}))
'''


@unittest.skipUnless(WINDOWS, 'the venv redirector exists only on Windows')
class RealWindowsVenvTest(unittest.TestCase):
    """End to end on Windows: a real venv, its real redirector, the real broker."""

    def test_popup_from_a_venv_is_accepted_and_keeps_the_venv(self):
        import venv
        with tempfile.TemporaryDirectory(prefix='yakala-venv-real-') as tmp:
            root = Path(tmp)
            venv.EnvBuilder(with_pip=False, symlinks=False).create(root / 'env')
            python = root / 'env/Scripts/python.exe'
            self.assertTrue(python.is_file())
            popup, driver, out = root / 'popup.py', root / 'driver.py', root / 'popup.json'
            popup.write_text(POPUP % (y.WIN_CAPTURE_SCHEMA, y.WIN_CAPTURE_VERSION), encoding='utf-8')
            driver.write_text(DRIVER, encoding='utf-8')
            env = inherited_env()
            env.update(YAKALA_VENV_TEST_OUT=str(out), PYTHONDONTWRITEBYTECODE='1')
            env.pop('__PYVENV_LAUNCHER__', None)
            done = subprocess.run([str(python), str(driver), str(SCRIPTS), str(popup)], env=env,
                                  capture_output=True, text=True, timeout=180)
            self.assertEqual(done.returncode, 0, done.stderr)
            result = json.loads(done.stdout.strip().splitlines()[-1])
            self.assertTrue(result['events']['ready'], result)
            self.assertIsNone(result['error'], result)
            child = json.loads(out.read_text(encoding='utf-8'))
            # The popup runs inside the venv, and it is the process the broker started.
            self.assertEqual(os.path.normcase(child['prefix']), os.path.normcase(result['prefix']))
            self.assertEqual(child['pid'], result['started'])


if __name__ == '__main__':
    unittest.main()
