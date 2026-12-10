#!/usr/bin/env python3
"""The vault's own CLI and engine, run inside a long-lived Beyin process.

The local web view (its `Core` class) was the first process to do this; the chat server
(`beyin_v3_sohbet`) is the second. Both need the same four things, kept here so they cannot
drift: load the CLI this runtime ships, run one CLI command in-process with the agent session
variables out of view, notice when an update or rollback replaced the code under a running
process, and open the index read-only. The web view keeps its private copy for now; this
module reproduces it without changing it.

Nothing here prints: a chat server owns stdout for its protocol, and `cli.main(...,
return_result=True)` already returns its result instead of printing it.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import tempfile

import beyin_v3_releases as releases

# Agent shells export these to subprocesses, and the CLI reads them to mark a write as that
# agent session's edit (#212) or to pick a session key. A process that a chat client starts
# from inside such a shell inherits them (an Antigravity child of a Claude Code shell carried
# the parent's CLAUDE_CODE_SESSION_ID and attributed its writes to it). BEYIN_V3_SESSION_ID
# is the CLI's own fallback (raw_env_session); CODEX_THREAD_ID names a Codex thread to
# `feedback`. None of them describes a chat conversation.
SESSION_VARIABLES = ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'PI_SESSION_ID',
                     'BEYIN_V3_SESSION_ID', 'CODEX_THREAD_ID')


VERSION = re.compile(r'(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})')


class CommandFailed(Exception):
    """A CLI command returned a non-zero code. `name` is the engine's error class name;
    `message` is the engine's own text and may quote note content or paths, so a caller that
    shows errors to a remote model must not pass it on."""

    def __init__(self, name, message, code):
        super().__init__(name)
        self.name = name
        self.message = message
        self.code = code


def load_cli(module_name='beyin_embedded_cli'):
    """The CLI this runtime ships: beyin_v3_cli.py when installed, scripts/beyin_v3.py in a checkout."""
    here = Path(__file__).resolve().parent
    for path in (here / 'beyin_v3_cli.py', here.parents[2] / 'scripts' / 'beyin_v3.py'):
        if path.is_file():
            spec = importlib.util.spec_from_file_location(module_name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise RuntimeError('Beyin CLI bulunamadı')


def scrub_session_environment(environ=None):
    """Remove the session variables for the rest of this process; return the names removed.

    For a long-lived server that is not itself an agent session. Unlike Runtime.run's
    per-call gap, this also covers code that reads the environment outside a CLI command,
    and it stays correct if a caller ever runs two commands at once. Only names are
    returned: the values are session identifiers and never leave this function.
    """
    environ = os.environ if environ is None else environ
    removed = []
    for name in SESSION_VARIABLES:
        if name in environ:
            environ.pop(name, None)
            removed.append(name)
    return removed


class Runtime:
    """The vault's own CLI and engine, loaded once for this process."""

    def __init__(self, vault, state, cli=None):
        self.vault = Path(vault).resolve()
        self.state = Path(state).resolve()
        self.cli = cli or load_cli()
        self.cli._ensure_scripts_path()
        self.engine = self.cli.load_engine()
        import beyin_v3_sync
        self.statuses = tuple(beyin_v3_sync.TASK_STATUSES)
        self.started_version = self.version()

    def version(self):
        """The release stamp, only when it is a small regular file holding a release version.

        It is published to clients as server information, so a link, a device, a large file or
        anything that is not `X.Y.Z` reads as unknown (None) instead of being passed on.
        """
        path = self.vault / '.beyin-version'
        try:
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 64:
                return None
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
            descriptor = os.open(path, flags)
            with os.fdopen(descriptor, 'rb') as stream:
                raw = stream.read(65)
            text = raw.decode('ascii').strip()
        except (OSError, UnicodeError):
            return None
        return text if VERSION.fullmatch(text) else None

    def update_pending(self):
        """An update or rollback is in progress: its journal is still in the state folder."""
        return releases.pending_transaction(self.state)

    def version_changed(self):
        """The vault's code is not the code this process loaded."""
        return self.version() != self.started_version

    def runtime_changed(self):
        """An update or rollback replaced the vault's code while this process holds the old one."""
        return self.update_pending() or self.version_changed()

    def run(self, *arguments, outside_check=True):
        """One CLI command in this process, exactly as `beyin.py <command>` would run it.

        The session variables are out of view for the call, as in the web view: a write from
        this process is not an agent session's edit. A server that called
        scrub_session_environment at start has nothing left to hide; the gap still protects a
        caller that did not. outside_check stays True by default: the outside-vault secret
        refusal is the CLI's own guard, and only a caller with its own policy (the web view,
        whose page is the owner's door) turns it off.
        """
        sessions = {name: os.environ.pop(name) for name in SESSION_VARIABLES if name in os.environ}
        try:
            result, code = self.cli.main(['--vault', str(self.vault), '--state', str(self.state), *arguments],
                                         return_result=True, outside_check=outside_check)
        finally:
            os.environ.update(sessions)
        if code:
            error = result if isinstance(result, dict) else {}
            raise CommandFailed(str(error.get('error') or ''), str(error.get('message') or ''), code)
        return result

    def refresh_index(self):
        """Bring the index up to date with the Markdown files, and nothing else.

        The engine's own read path (`context`, `journey`) refreshes this way: an index-only scan
        never replays the write journal, writes a receipt view or reconciles a homepage, so a
        reader cannot change a vault file. Returns the engine's sync result.
        """
        sessions = {name: os.environ.pop(name) for name in SESSION_VARIABLES if name in os.environ}
        try:
            return self.cli.load_sync()(self.vault, self.state).sync(index_only=True)
        finally:
            os.environ.update(sessions)

    def run_json(self, command, payload, owner='embedded', outside_check=True):
        """A JSON-input CLI command; the request file stays in a private folder of the state."""
        directory = self.state / owner
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle, name = tempfile.mkstemp(prefix='istek-', suffix='.json', dir=directory)
        try:
            with os.fdopen(handle, 'w', encoding='utf-8') as stream:
                json.dump(payload, stream, ensure_ascii=False)
            return self.run(command, '--file', name, outside_check=outside_check)
        finally:
            try:
                os.unlink(name)
            except OSError:
                pass

    def store(self, busy_timeout=10):
        """The index, read-only: no reader here may change the vault or the state.

        ValueError when the index does not exist yet or belongs to another vault.
        """
        return self.engine.MemoryStore(self.state, self.vault, read_only=True, busy_timeout=busy_timeout)

    @staticmethod
    def row(store, ident):
        """One index record by id, as stored; None when there is none. No gate applied."""
        if not isinstance(ident, str) or not ident:
            return None
        with store._connect() as db:
            found = db.execute('SELECT payload FROM records WHERE id=?', (ident,)).fetchone()
        return json.loads(found[0]) if found else None
