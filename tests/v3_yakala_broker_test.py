import io
import os
import queue
import subprocess
import threading
import time
import types
import unittest
from unittest.mock import patch

from v3_yakala_helpers import YakalaCase
from v3_yakala_window_helpers import listen
from v3_yakala_windows_test import FakeSession, MODULE, wait_until, yakala as y

# The pipe format of the public 3.12.0 release, copied literally. After `beyin.py update` the
# listener keeps running its 3.12.0 state copy until `yakala kur`, while every warm popup starts
# from the updated vault module; after a rollback it is the other way round.
RELEASED_3_12_0 = {'schema': 3, 'version': 'win-capture-2026.10.13-r2'}
CURRENT_MESSAGE, CURRENT_VALID = y._protocol_message, y._protocol_valid
LISTENER_KINDS = ('ACTIVATE', 'FOCUS', 'STOP')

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
        self.ready_seen = self.eof_queued = self.done_seen = False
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
        if self.mode in ('exit_delayed_done', 'exit_stuck_reader') and message['type'] == 'ACTIVE':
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
        self.process.returncode = 0
        self.test.events.append(('reaped', self.process.pid))

    def finish(self, timeout=0):
        pass

class BrokerRecoveryTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.session = FakeSession()
        self.owners, self.brokers, self.events, self.overlaps = [], [], [], []
        self.modes = []
        self.fail_cleanup = False
        self.listener = None
        broker_class = y._WindowsPopupBroker
        def make_broker(*args, **kwargs):
            broker = broker_class(*args, validate_window=lambda hwnd, pid: hwnd == 111, **kwargs)
            self.brokers.append(broker)
            return broker
        self.session.install(self)
        self.enterContext(patch.multiple(broker_class, WARM_TIMEOUT=0.08, ACTIVE_TIMEOUT=0.08, RETRY_DELAY=0.02))
        self.enterContext(patch.multiple(y, _clipboard_sequence=lambda: 10, windows_context=lambda read_url=True: {'schema': 2, 'hwnd': 42},
                                         _OwnedProcess=self.spawn, _JsonPipe=lambda reader, writer: reader,
                                         _WindowsPopupBroker=make_broker))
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
        self.listener, self.result = listen(self.vault, MODULE, 'ctrl+alt+b', self.state)
        self.assertTrue(wait_until(lambda: bool(self.brokers), 5))
        return self.brokers[0]

    def stop(self):
        for owner in self.owners:
            owner.reader_release.set()
        if self.listener:
            y._windows_stop_listener(self.vault, timeout=5)
            self.listener.join(5)
            self.assertFalse(self.listener.is_alive())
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
        old, new = (owner.process.pid for owner in self.owners[-2:])
        self.assertLess(self.events.index(('reaped', old)), self.events.index(('spawn', new)))

    def press(self):
        self.session.press(0x4003, ord('B'))

    def test_activation_timeout_does_not_replay_capture_and_next_key_works(self):
        ready = threading.Event()
        spawn = self.spawn
        def delayed(*args, **kwargs):
            ready.wait(5)
            return spawn(*args, **kwargs)
        with patch.object(y, '_OwnedProcess', delayed):
            broker = self.start('activation_timeout', 'normal')
            broker.press({'schema': 2, 'hwnd': 42})
            broker.press({'schema': 2, 'hwnd': 99})
            ready.set()
        self.assert_recovered()
        self.assertEqual(self.owners[1].sent, [])
        self.assertIn('DONE olmadan', self.log())
        self.press()
        self.assertTrue(wait_until(lambda: bool(self.owners[1].sent), 5))
        before, after = self.owners[0].sent[0], self.owners[1].sent[0]
        self.assertEqual((before['type'], after['type']), ('ACTIVATE', 'ACTIVATE'))
        self.assertEqual(before['context']['hwnd'], 42)
        self.assertNotEqual(before['capture_id'], after['capture_id'])
        self.assertNotEqual(before['instance'], after['instance'])
        self.assertEqual(sum(m['type'] == 'ACTIVATE' for m in self.owners[0].sent), 1)

    def test_final_packets_before_eof_or_after_exit_do_not_replay_the_capture(self):
        self.start('exit_delayed_done', 'eof_delayed_done', 'eof_delayed_active_done', 'normal')
        for count in range(2, 5):
            self.press()
            self.assert_recovered(count)
            previous = self.owners[-2]
            self.assertTrue(previous.done_seen)
            self.assertEqual(sum(m['type'] == 'ACTIVATE' for m in previous.sent), 1)
            self.assertEqual(self.owners[-1].sent, [])
            self.assertNotIn('gecici hata', self.log())

    def test_stuck_reader_after_exit_has_bounded_wait_and_does_not_replay_capture(self):
        self.start('exit_stuck_reader', 'normal')
        self.press()
        self.assert_recovered()
        self.assertTrue(self.owners[0].read_thread.is_alive())
        self.assertFalse(self.owners[0].done_seen)
        self.assertEqual(self.owners[1].sent, [])
        self.assertIn('1/3 gecici hata', self.log())

    def test_third_recent_failure_wakes_listener_and_releases_hotkey(self):
        broker = self.start('warm_timeout', 'exit_ready', 'warm_timeout')
        self.listener.join(5)
        self.assertFalse(self.listener.is_alive())
        self.assertIn('3/3 gecici hata', broker.error)
        self.assertEqual((self.result['code'], self.session.hotkeys), (broker.error, {}))
        self.assertFalse(y._windows_listener_running(self.vault))
        self.assertEqual(len(self.owners), 3)
        self.assertTrue(all(owner.process.poll() is not None for owner in self.owners))
        self.assertEqual(self.overlaps, [])

    def test_cleanup_failure_is_terminal_and_keeps_ownership(self):
        self.fail_cleanup = True
        broker = self.start('warm_timeout')
        self.listener.join(5)
        self.assertFalse(self.listener.is_alive())
        self.assertEqual(broker.error, 'TimeoutExpired')
        self.assertIs(broker.owned, self.owners[0])
        self.assertEqual((len(self.owners), self.overlaps, self.session.hotkeys), (1, [], {}))

    def capture_round_trip(self, mode, valid):
        self.start(mode, mode)
        self.assertTrue(wait_until(lambda: self.owners and self.owners[0].ready_seen and self.ready(), 5))
        first = self.owners[0]
        self.press()
        self.assertTrue(wait_until(lambda: hasattr(first, 'capture_id'), 5))
        broker = self.brokers[0]
        for _ in range(3):
            self.assertTrue(broker.press(dict(schema=2, hwnd=99, pencere='other window')))
        self.assertTrue(wait_until(lambda: any(m['type'] == 'FOCUS' for m in first.sent), 5))
        self.assertEqual([m['type'] for m in first.sent].count('ACTIVATE'), 1)
        self.assertTrue(all(m['capture_id'] == first.capture_id for m in first.sent))
        first.packets.put(first.message('DONE', first.instance, capture_id=first.capture_id))
        first.process.returncode = 0
        self.assert_recovered()
        self.assertTrue(first.done_seen)
        self.assertNotIn('gecici hata', self.log())
        for message in first.sent:
            self.assertTrue(valid(message, first.instance, LISTENER_KINDS), message)

    def test_all_wire_kinds_remain_compatible_including_error_and_stop(self):
        instance = 'a' * 32
        for kind in ('READY', 'ACTIVE', 'DONE', 'ERROR', *LISTENER_KINDS):
            self.assertTrue(released_valid(CURRENT_MESSAGE(kind, instance), instance, (kind,)), kind)
            self.assertTrue(CURRENT_VALID(released_message(kind, instance), instance, (kind,)), kind)

    def test_old_listener_after_update(self):
        with patch.object(y, '_protocol_message', released_message), patch.object(y, '_protocol_valid', released_valid):
            self.capture_round_trip('normal', CURRENT_VALID)

    def test_old_popup_after_rollback(self):
        self.capture_round_trip('released_3_12_0', released_valid)

class JsonPipeDirectTest(unittest.TestCase):
    def test_malformed_message_is_terminal(self):
        pipe = y._JsonPipe(io.BytesIO(b'invalid\n{"type":"READY"}\n'), io.BytesIO())
        self.addCleanup(pipe.finish)
        self.assertTrue(pipe.failed.wait(1))
        self.assertIsNone(pipe.receive())

    def test_activation_reaches_the_reader_over_a_real_pipe(self):
        read, write = os.pipe()
        pipe = y._JsonPipe(os.fdopen(read, 'rb'), os.fdopen(write, 'wb'))
        self.addCleanup(pipe.finish)
        self.addCleanup(pipe.writer.close)
        message = released_message('ACTIVATE', 'a' * 32, context={'pencere': 'Şehir'})
        self.assertTrue(pipe.send(message))
        self.assertTrue(wait_until(lambda: pipe.receive() == message, 5))
