"""Shared stand-ins for the Yakala window, reader and listener tests; no desktop, clipboard or process is used."""
import contextlib
import ctypes
import io
import json
import os
from pathlib import Path
import sys
import threading
import types
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_yakala as y  # noqa: E402


def seen(module, **values):
    """`os` or `sys` as the capture module sees it; patching the real one would change the whole test process."""
    return types.SimpleNamespace(**{**vars(module), **values})


def fake_tkinter(**names):
    """Patches `import tkinter` with a module that holds `names` and a font that measures 6 pixels a letter."""
    fake, fake.font = types.ModuleType('tkinter'), types.ModuleType('tkinter.font')
    fake.font.Font = lambda **_options: types.SimpleNamespace(measure=lambda text: len(text) * 6)
    vars(fake).update(names)
    return patch.dict(sys.modules, {'tkinter': fake, 'tkinter.font': fake.font})


def read_packet(main, kind, request, name='nt', platform=sys.platform):
    """The packet a reader child (`main`) writes for `request`: raw bytes, or a value sent as JSON."""
    raw = request if isinstance(request, bytes) else json.dumps(request).encode('utf-8')
    output = io.BytesIO()
    streams = seen(sys, stdin=types.SimpleNamespace(buffer=io.BytesIO(raw)),
                   stdout=types.SimpleNamespace(buffer=output), platform=platform)
    with patch.object(y, 'sys', streams), patch.object(y, 'os', seen(os, name=name)):
        assert main(kind) == 0
    return y._parse_read_packet(output.getvalue())


def dialog_prompt(source):
    """The prompt as AppleScript reads it back from the one string literal `source` starts with, and the rest."""
    head = 'set argv to {"'
    assert source.startswith(head), source[:80]
    prompt, index = [], len(head)
    while source[index] != '"':
        index += source[index] == '\\'
        prompt.append(source[index])
        index += 1
    return ''.join(prompt), source[index:]


def listen(vault, script, spec, state):
    """The real Windows listener on its own thread -> (thread, {'code': exit code or message})."""
    result = {}

    def run():
        try:
            result['code'] = y.listen_windows(vault, script, spec, state)
        except SystemExit as exc:
            result['code'] = exc.code
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, result


@contextlib.contextmanager
def window_model(tkinter, clip='', payload=None, windows=False, fresh=False, shot=None, platform=None):
    """popup() with everything outside its own code replaced -> the clipboard image reader's mock.

    `tkinter` holds the stand-ins of the tkinter names; os and sys are replaced only as the capture
    module sees them, so pathlib keeps the host's own flavour.
    """
    returned = dict(_clipboard=clip, _windows_clipboard={**(payload or {}), 'text': clip, 'sequence': 77},
                    clipboard_fresh=fresh, window_image=shot, _win_monitor=(-1920, 0, 0, 1080), _win_focus=True)
    replaced = dict(windows_enrich=lambda value, cancel=None: value,
                    _windows_prepare=lambda root, ctx, vault, state, session=None: y._collect_windows(ctx, vault, state),
                    _font=lambda size, weight='normal': ('Segoe UI', size, weight))
    with contextlib.ExitStack() as patches:
        def enter(patcher):
            return patches.enter_context(patcher)
        enter(fake_tkinter(**{'TclError': RuntimeError, **tkinter}))
        enter(patch.object(sys, 'platform', platform or sys.platform))
        enter(patch.object(y, 'os', seen(os, name='nt' if windows else 'posix')))
        if not windows and os.name == 'nt':
            # The commit lock's OS primitive belongs to the real host; Windows has no fcntl.
            enter(patch.object(y, '_WindowsCommitLock', lambda _vault: contextlib.nullcontext()))
        for name, value in returned.items():
            enter(patch.object(y, name, return_value=value))
        for name, function in replaced.items():
            enter(patch.object(y, name, side_effect=function))
        for name in ('_win_dpi', '_win_managed_chrome', '_win_place', '_win_escape_guard', '_style_mac'):
            enter(patch.object(y, name))
        enter(patch.object(y.subprocess, 'run'))
        yield enter(patch.object(y, '_clipboard_payload', return_value=payload))


@contextlib.contextmanager
def escape_guard(held=(), foreground=42, **root):
    """The real Esc hook of popup 99 over source window 42 -> (key, root, dismiss, user32).

    `held` are the keys already down; key() feeds the hook one event and returns its answer:
    1 when the key was consumed, 73 when it went on to the next hook.
    """
    user, kernel, dismiss = Mock(), Mock(), Mock()
    root = types.SimpleNamespace(after=Mock(), **root)
    user.GetForegroundWindow.return_value = foreground
    user.GetAsyncKeyState.side_effect = lambda key: -32768 if key in held else 0
    user.SetWindowsHookExW.return_value = 100
    user.CallNextHookEx.return_value = 73
    kernel.GetModuleHandleW.return_value = 1

    def key(vk, message=0x100, flags=0, code=0):
        event = (ctypes.c_uint32 * 6)(vk, 0, flags, 0, 0, 0)  # KBDLLHOOKSTRUCT
        return user.SetWindowsHookExW.call_args.args[1](code, message, ctypes.addressof(event))
    with patch.object(ctypes, 'WinDLL', side_effect=lambda name, **_kw: user if name == 'user32' else kernel, create=True), \
            patch.object(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, create=True):
        stop = y._win_escape_guard(root, 99, 42, dismiss)
        try:
            yield key, root, dismiss, user
        finally:
            stop()
