"""Warm popup lifetime and real byte-pipe protocol, without a Windows desktop."""
import json
import os
import sys
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

from v3_yakala_helpers import YakalaCase

from v3_yakala_pano_test import Canvas, Entry, Label, Root, StringVar, yakala
from v3_yakala_window_helpers import seen, window_model

class WarmRoot(Root):
    def __init__(self, action, trace, active):
        super().__init__([])
        self.action, self.trace, self.active = action, trace, active
        self.loops, self.dispatching, self.quitting = 0, False, False
        self.protocols = {}

    def protocol(self, event, handler):
        self.protocols[event] = handler

    def quit(self):
        self.quitting = True

    def deiconify(self):
        if self.action == 'early-wm':
            self.protocols['WM_DELETE_WINDOW']()

    def destroy(self):
        self.trace.append(('destroy', self.dispatching))
        super().destroy()
        if self.action == 'destroy-error':
            raise RuntimeError('synthetic Tk teardown failure')

    def mainloop(self):
        self.loops += 1
        self.quitting = False
        if self.loops == 1:
            deadline = time.monotonic() + 2
            while self.alive and not self.quitting and time.monotonic() < deadline:
                handler, args = self.timers.pop(0)
                handler(*args)
                time.sleep(0.001)  # let the actual IPC reader enqueue ACTIVATE
            if not self.quitting:
                raise AssertionError('ACTIVATE was not delivered')
            return
        if not self.active.wait(2):
            raise AssertionError('ACTIVE was not written')
        self.dispatching = True
        try:
            if self.action == 'canvas':
                item, = [ix for ix, row in self.canvas.items.items() if row.get('text') == '×']
                self.canvas.tag_bind(item, '<Button-1>')(None)
            elif self.action in ('wm', 'early-wm', 'destroy-error'):
                self.protocols['WM_DELETE_WINDOW']()
            elif self.action == 'escape':
                self.bound['<Escape>'](types.SimpleNamespace(state=0))
            elif self.action == 'save':
                self.entry.type('synthetic note')
                self.bound['<Return>'](None)
                for _ in range(40):
                    if self.quitting or not self.alive:
                        break
                    handler, args = self.timers.pop(0)
                    handler(*args)
            if not self.quitting and self.alive:
                raise AssertionError('popup event did not exit its Tk loop')
        finally:
            self.dispatching = False
        self.trace.append(('mainloop-return', False))

class WarmPopupTeardownTest(YakalaCase):
    def test_active_dismiss_unwinds_before_single_destroy_and_done(self):
        for action in ('canvas', 'wm', 'escape', 'save', 'prepare-cancel', 'early-wm',
                       'prepare-error', 'destroy-error'):
            with self.subTest(action=action):
                root, trace, messages, capture, result = self.warm_window(action)
                saved = action == 'save'
                status = 'yakalandi' if saved else 'vazgecildi'
                if action == 'prepare-error':
                    self.assertIsInstance(result, RuntimeError)
                    self.assertEqual(str(result), 'synthetic preparation failure')
                else:
                    self.assertEqual(result, {'status': status})
                self.assertEqual(capture.call_count, int(saved))
                ran_active = action not in ('prepare-cancel', 'early-wm', 'prepare-error')
                self.assertEqual(root.loops, 2 if ran_active else 1)
                lifecycle = [event for event in trace if event[0] not in ('READY', 'ACTIVE')]
                expected = [('mainloop-return', False)] if ran_active else []
                self.assertEqual(lifecycle, expected + [('destroy', False), ('DONE', False)])
                self.assertEqual([message['type'] for message in messages], ['READY', 'ACTIVE', 'DONE'])
                self.assertEqual(messages[-1]['capture_id'], 'b' * 32)
                self.assertEqual(messages[-1]['status'], status)

    def warm_window(self, action):
        trace, active, messages = [], threading.Event(), []
        root = WarmRoot(action, trace, active)
        read_fd, write_fd = os.pipe()

        def record(data):
            msg = json.loads(data)
            messages.append(msg)
            trace.append((msg['type'], False))
            if msg['type'] == 'ACTIVE':
                active.set()
            if msg['type'] == 'DONE':
                parent.close()  # release the reader at the end of the conversation
            return len(data)

        tk = dict(Tk=lambda: root, Canvas=Canvas, Entry=Entry, Label=Label, StringVar=StringVar)
        prepared = dict(context={}, clip='', image=None, shot=None, sources=[], sequence=None)
        prepare = Mock(return_value=None if action == 'prepare-cancel' else prepared)
        if action == 'prepare-error':
            prepare.side_effect = RuntimeError('synthetic preparation failure')
        capture = Mock(return_value={'status': 'yakalandi'})
        with os.fdopen(read_fd, 'rb') as incoming, os.fdopen(write_fd, 'wb') as parent, window_model(tk, windows=True), \
                patch.multiple(yakala, _win_hwnd=Mock(return_value=123), _win_monitor=Mock(return_value=None),
                               agent_settings=Mock(return_value={'client': 'kapali'}), _windows_prepare=prepare,
                               capture=capture, sys=seen(sys, stdin=types.SimpleNamespace(buffer=incoming),
                                                        stdout=types.SimpleNamespace(buffer=Mock(write=record)),
                                                        platform='win32')):
            msg = yakala._protocol_message('ACTIVATE', 'a' * 32, capture_id='b' * 32,
                                           context={'schema': 2}, source_hwnd=0)
            parent.write((json.dumps(msg) + '\n').encode('ascii'))
            parent.flush()
            try:
                result = yakala.warm_popup(self.vault, self.state, 'a' * 32)
            except RuntimeError as exc:
                result = exc
            return root, trace, messages, capture, result

if __name__ == '__main__':
    unittest.main()
