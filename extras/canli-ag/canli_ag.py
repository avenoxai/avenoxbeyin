#!/usr/bin/env python3
"""Canlı ağ: a read-only 3D view of one Beyin vault with live read and write events.

Listens on 127.0.0.1 only and answers only a browser that came in through its one-time login link.
Never writes the vault or the state and fetches nothing from the network. A read event means Beyin
put the note's text into a conversation (`note-usage.sqlite3`); a write event is a changed Markdown file.
"""
import argparse
from collections import Counter
from contextlib import closing
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import posixpath
import queue
import re
import secrets
import shutil
import socketserver
import sqlite3
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit
import webbrowser

if __name__ == '__main__':
    sys.dont_write_bytecode = True  # the Beyin modules may be loaded from inside the vault

HERE = Path(__file__).resolve().parent
STATIC = HERE / 'static'
TYPES = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css'}
# The only files that are served. A path from a request is looked up here and never opened itself:
# on Windows an encoded \\host\share in it would already be a network connection.
PAGES = {path.relative_to(STATIC).as_posix(): path for path in STATIC.rglob('*') if path.suffix in TYPES}
PAGES[''] = PAGES['index.html']
PORT = 7420
MAX_NOTE = 512 * 1024
MAX_HEADINGS = 60
MAX_CONNECTIONS = 32
MAX_SESSIONS = 16
SOCKET_TIMEOUT = 10
POLL_SECONDS = 1.0
BLANKS = re.compile(r'[^\S\n]{100,}')
HEADERS = (
    ('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    ('X-Content-Type-Options', 'nosniff'),
    ('Referrer-Policy', 'no-referrer'),
    ('Cross-Origin-Resource-Policy', 'same-origin'),
    ('Cross-Origin-Opener-Policy', 'same-origin'),
    ('Cache-Control', 'no-store'),
)
HOP = ('<!doctype html><html lang="tr"><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
       '<link rel="icon" href="data:,"><meta http-equiv="refresh" content="0;url={0}"><title>Canlı ağ</title>'
       '<p><a href="{0}" rel="noreferrer">Canlı ağı aç</a></p></html>')
LOCKED = ('<!doctype html><html lang="tr"><meta charset="utf-8"><link rel="icon" href="data:,"><title>Canlı ağ</title>'
          '<p>Bu sayfa oturum ister. Canlı ağın açık olduğu pencerede Enter\'a bas; yeni bir giriş bağlantısı açılır.</p></html>')


def _core(vault):
    """Beyin's own privacy rules: from this checkout, else from the vault's installed runtime."""
    checkout, installed = HERE.parents[1] / 'template/.claude/scripts', vault / '.claude/scripts'
    folder = next((folder for folder in (checkout, installed) if (folder / 'beyin_v3.py').is_file()), None)
    if folder is None:
        raise SystemExit(f'Beyin kodu bulunamadı: {installed}')
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
    if folder == installed:
        try:
            import beyin_v3_import_guard
            beyin_v3_import_guard.protect(str(folder))  # a stray json.py in the vault never runs
        except ImportError:
            pass  # an older runtime


class Source:
    def __init__(self, vault, state):
        self.vault, self.state = Path(vault).resolve(), Path(state)
        _core(self.vault)
        self.lock = threading.RLock()
        self.cache = {}      # path -> ((mtime, size), created or changed, record id, note or None when it may not be shown, file state)
        self.held = {}       # new files another program did not let go of yet -> start of the poll that met them
        self.known = {}      # path -> stamp of every file seen by a poll, on screen or not
        self.before = set()  # what was on screen at the previous poll
        self.since = None    # start of the previous poll
        self.read = {}       # (database, query) -> state of the file, rows read from it
        self.reads = {}      # row id -> read times already announced

    # Notes -----------------------------------------------------------------
    def _files(self):
        """(path, stat) of the files Beyin's sync would read. Raises OSError when the vault itself is out of reach."""
        from beyin_v3 import sensitive_excluded
        from beyin_v3_index import exclusions, path_excluded, root_keys
        from beyin_v3_projections import is_receipt_view_source
        from beyin_v3_source_paths import scan_skips_dir, scan_skips_file, stamped_copy
        from beyin_v3_sync import _utf8_name
        excluded, report = exclusions(self.state, self.vault)
        if report and report.get('error'):
            return  # an unreadable exclusion list hides everything, as in Beyin's own web view
        # Pages on which Beyin repeats its receipts, also when somebody has edited their first lines since.
        views = {path for table in ('receipt_views', 'receipt_flat_views') for path, in self._rows('memory.sqlite3', f'SELECT path FROM {table}')}
        roots, pending = root_keys(report), [('', str(self.vault))]
        while pending:
            prefix, folder = pending.pop()
            try:
                with os.scandir(folder) as found:
                    entries = sorted(found, key=lambda entry: entry.name)
            except OSError:
                if not prefix:
                    raise  # an unplugged disk is not a vault whose notes were all deleted
                continue
            if not prefix and not entries and self.known:
                raise OSError('the vault folder is empty')  # the same for a disk that leaves its mount point behind
            if prefix and any(entry.name == '.git' for entry in entries):
                continue  # another project's repository
            for entry in entries:
                name = entry.name
                try:
                    if not _utf8_name(name) or entry.is_symlink():
                        continue
                    if entry.is_dir():
                        # realpath() also catches a Windows junction, which is_symlink() does not.
                        if (not scan_skips_dir(name, sensitive_excluded) and not path_excluded(prefix + name + '/x.md', excluded, roots)
                                and os.path.realpath(entry.path) == entry.path):
                            pending.append((prefix + name + '/', entry.path))
                    elif (entry.is_file() and not scan_skips_file(name) and not stamped_copy(name)  # a named pipe would never end
                            and prefix + name not in views and not is_receipt_view_source(prefix + name)):
                        yield prefix + name, entry.stat()
                except OSError:
                    continue

    def _parse(self, relative, info):
        """(record id, note); the note is None when Beyin would not hand it out, and both are None for a file that is
        no note to it at all. Raises OSError when the file cannot be read right now."""
        from beyin_v3 import MemoryStore, _untrusted, effective_visibility
        from beyin_v3_lint import _lines_outside_code, extract_markdown_links, extract_wikilinks
        from beyin_v3_passage import _heading
        from beyin_v3_sync import SyncEngine
        try:
            _, metadata, body, _ = SyncEngine._read_source(self.vault / relative, info)
            if metadata.get('kind') == 'receipt' or metadata.get('generated') is True:
                return None, None  # Beyin's own pages repeat other notes, also ones made private since
            record = metadata.get('id', 'md-' + hashlib.sha256(relative.encode()).hexdigest()[:24])
            store = MemoryStore.__new__(MemoryStore)  # only for its checks: opening the store would write
            store.vault_root = self.vault
            store._source = lambda name, **_: name  # _files() has looked at the path already
            store._validate(dict(metadata, id=record, source=relative, text=body))
            if info.st_size > MAX_NOTE:
                return record, None
            if effective_visibility(metadata) not in ('internal', 'public') or _untrusted(metadata):
                return record, None
            json.dumps(metadata, ensure_ascii=False).encode()  # half an emoji is not text
        except (ValueError, TypeError, RecursionError):
            return None, None
        # A homepage repeats facts of other notes, and only Beyin itself knows which of them still count.
        if metadata.get('workspace_homepage') is True or '<!-- beyin-field:' in body or '<!-- beyin-homepage-create:' in body:
            return record, None
        body = body.removeprefix('\ufeff').replace('\r\n', '\n')
        plain = list(_lines_outside_code(body, blank_inline_code=False))
        found = [(at, *(_heading(line) or (0, ''))) for at, line in plain]
        headings = [{'text': title, 'level': level, 'line': at - 1} for at, level, title in found if title]
        title = metadata.get('title')
        if not isinstance(title, str) or not title.strip():
            title = headings[0]['text'] if headings and headings[0]['level'] == 1 else Path(relative).stem
        if headings and headings[0]['level'] == 1:
            headings = headings[1:]
        links = [('wiki', link['file_target'], link['raw']) for link in extract_wikilinks(body)]
        # That pattern tries every blank of a long run again; nobody writes a link with a hundred of them.
        links += [('md', link['file_target'], link['raw']) for link in extract_markdown_links(BLANKS.sub(' ', body))]
        return record, {'id': relative, 'title': title.strip()[:160] or Path(relative).stem, 'folder': relative.split('/')[0] if '/' in relative else '',
                        'words': sum(len(line.split()) for _, line in plain), 'headings': headings[:MAX_HEADINGS], 'links': links, 'body': body}

    def notes(self):
        """{path: note} for everything that may be shown; a file is read again only when its size or time changed."""
        with self.lock:
            fresh, held = {}, {}
            for relative, info in self._files():
                if relative in self.held:
                    held[relative] = self.held[relative]
                old, stamp = self.cache.get(relative), (info.st_mtime_ns, info.st_size)
                state = (*stamp, info.st_ctime_ns, info.st_ino)
                if old and old[4] == state:
                    fresh[relative] = old
                    continue
                try:
                    record, note = self._parse(relative, info)
                except OSError:  # held by an antivirus or a sync tool: keep what was there, try again next time
                    if old:
                        fresh[relative] = old
                    else:
                        held.setdefault(relative, self.since)  # poll() announces it once it can be read
                    continue
                if note:
                    del note['body']
                fresh[relative] = (stamp, max(info.st_mtime, info.st_ctime), record, note, state)
            self.cache, self.held = fresh, held
            # Like Beyin, show no copy at all of an id that is there twice: one of them may be the private one.
            count = Counter(record for _, _, record, _, _ in fresh.values() if record)
            return {name: dict(note, mtime=stamp[0] / 1e9) for name, (stamp, _, record, note, _) in fresh.items() if note and count[record] == 1}

    @staticmethod
    def _resolver(notes):
        """How Beyin's own link check reads a target, over the notes on screen only."""
        from beyin_v3_lint import _norm_key, resolve_wikilink
        index = {'by_rel': {_norm_key(name): name for name in notes}, 'by_basename': {}}
        for name in notes:
            index['by_basename'].setdefault(_norm_key(Path(name).name[:-3]), []).append(name)

        def resolve(origin, kind, target):
            if kind == 'wiki':
                found = resolve_wikilink(None, target, origin, index) if target else {}
                return found.get('resolved_path') if found.get('candidate_count', 1) == 1 else None  # never guess
            target = target.replace('\\', '/')
            target = target.lstrip('/') if target.startswith('/') else posixpath.join(posixpath.dirname(origin), target)
            return index['by_rel'].get(_norm_key(posixpath.normpath(target)))
        return resolve

    def graph(self):
        with self.lock:
            notes = self.notes()
            resolve, links, seen = self._resolver(notes), [], set()
            for name, note in notes.items():
                for kind, target, _ in note['links']:
                    other = resolve(name, kind, target)
                    pair = frozenset((name, other))
                    if other and other != name and pair not in seen:
                        seen.add(pair)
                        links.append([name, other])
            reads = {}
            for _, source, _, injected in self._usage():
                reads[source] = reads.get(source, 0) + injected
        return {'vault': self.vault.name, 'links': links, 'notes': [
            {key: note[key] for key in ('id', 'title', 'folder', 'words', 'headings', 'mtime')}
            | {'reads': reads.get(name, 0)} for name, note in sorted(notes.items())]}

    def text(self, name):
        """One note as it is on disk now, with {link as written: note it leads to}."""
        with self.lock:
            shown = self.notes()
            if name not in shown:
                return None
            try:
                _, note = self._parse(name, os.stat(self.vault / name))
            except OSError:
                return None
            if not note:
                return None
            resolve = self._resolver(shown)
            links = {raw.lstrip('!').strip(): resolve(name, kind, target) for kind, target, raw in note['links']}
        return {'id': name, 'title': note['title'], 'text': note['body'], 'links': {raw: other for raw, other in links.items() if other}}

    # Events ----------------------------------------------------------------
    def _rows(self, database, query):
        """Rows of one of Beyin's databases. Beyin does not wait for a reader, so the file is opened only after it has
        changed; while it cannot be read, what was read last still counts."""
        path, state, last = self.state / database, [], self.read.get((database, query), (None, []))
        for file in (path, Path(f'{path}-wal')):
            try:
                info = os.stat(file)
                state.append((info.st_mtime_ns, info.st_size))
            except OSError:
                state.append(None)
        if state == last[0]:
            return last[1]
        rows = []
        if state[0]:
            try:
                with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.3)) as db:
                    rows = db.execute(query).fetchall()
            except sqlite3.Error as exc:
                if 'no such table' not in str(exc):
                    return last[1]
        self.read[database, query] = state, rows
        return rows

    def _usage(self):
        """[(row id, path, read times, number of reads)]; Beyin keeps the times of the last ten only."""
        usage = []
        for row, source, recent, injected in self._rows('note-usage.sqlite3', 'SELECT id, source, recent, injected FROM notes'):
            try:
                usage.append((row, source, {float(at) for at in json.loads(recent)}, int(injected)))
            except (TypeError, ValueError):
                continue
        return usage

    def _there(self, name):
        """False only for a file that is really gone, not for one in a folder that is closed right now."""
        try:
            os.lstat(self.vault / name)
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            pass
        return True

    def poll(self):
        """Events since the previous call; the first call only sets the starting point. The kind 'change'
        says that the graph differs although nothing was read, written or deleted."""
        with self.lock:
            now, before = time.time(), self.before
            notes, reads, events, change = self.notes(), {}, [], False
            started, self.since, self.before = self.since, now, set(notes)
            stamps = {name: entry[0] for name, entry in self.cache.items()}
            fresh = {name for name in notes if name not in self.known}
            moved = {stamps[name] for name in fresh}
            left = {self.known.get(name) for name in before if name not in stamps}
            for name in notes:
                stamp, touched = stamps[name], self.cache[name][1]
                if name in fresh:
                    begin = self.held.pop(name, started)
                    # A file that was only hidden, excluded or moved until now has not been written.
                    if stamp in left or begin is None or touched < begin - 2:
                        change = True
                    else:
                        events.append({'kind': 'write', 'id': name, 'at': min(touched, now)})
                elif self.known[name] != stamp:
                    events.append({'kind': 'write', 'id': name, 'at': stamp[0] / 1e9})
                elif name not in before:
                    change = True
            for name in before:
                if name in notes:
                    continue
                if self.known.get(name) in moved or self._there(name):
                    change = True
                else:
                    events.append({'kind': 'delete', 'id': name, 'at': now})
            self.known = {name: stamp for name, stamp in self.known.items() if name in stamps or self._there(name)} | stamps
            for row, source, times, _ in self._usage():
                reads[row] = times
                if source in notes:
                    events += [{'kind': 'read', 'id': source, 'at': at} for at in times - self.reads.get(row, set())]
            self.reads = reads
            if started is None:
                return []
            return sorted(events, key=lambda event: event['at']) + ([{'kind': 'change'}] if change else [])

    def _write_rows(self):
        """(hash of the path, time) from the write log that belongs to the current index."""
        found = self._rows('memory.sqlite3', "SELECT value FROM metadata WHERE key = 'write_log_generation'")
        try:
            from beyin_v3_writelog import log_path
            name = log_path(self.state, found[0][0] if found else None).name
        except (ImportError, ValueError):
            return []
        return self._rows(name, 'SELECT source, at FROM write_log')

    def history(self, limit=200):
        """Reads and writes Beyin still has on record, oldest first."""
        with self.lock:
            notes, usage, rows = self.notes(), self._usage(), self._write_rows()
        by_hash = {hashlib.sha256(name.encode()).hexdigest()[:24]: name for name in notes}
        writes = {name: set() for name in notes}
        for source, at in rows:
            if source in by_hash:
                writes[by_hash[source]].add(at)
        for name, times in writes.items():
            if not any(abs(at - notes[name]['mtime']) < 10 for at in times):
                times.add(notes[name]['mtime'])
        events = [{'kind': 'read', 'id': source, 'at': at} for _, source, times, _ in usage if source in notes for at in times]
        events += [{'kind': 'write', 'id': name, 'at': at} for name, times in writes.items() for at in times]
        return sorted(events, key=lambda event: event['at'])[-limit:]


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != 'win32'  # on Windows it would share a port already in use

    def __init__(self, address, source):
        self.source, self.clients, self.guard = source, set(), threading.Lock()
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.sessions, self.token = [], None
        # A browser sends a cookie to every port of 127.0.0.1. Tied to this path, no other local server gets it.
        self.home = f'/s/{secrets.token_urlsafe(18)}/'
        super().__init__(address, Handler)

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)  # HTTPServer's own version would ask a name server
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):  # a closed browser tab is not an error
            super().handle_error(request, client_address)

    def login_link(self):
        """A link that opens one session, once; a new link ends the previous one."""
        self.token = secrets.token_urlsafe(24)
        return f'http://127.0.0.1:{self.server_port}/?token={self.token}'

    def open_session(self, token):
        with self.guard:
            if not self.token or not hmac.compare_digest(token.encode(), self.token.encode()):
                return None
            self.token = None
            self.sessions = [*self.sessions, secrets.token_urlsafe(24)][-MAX_SESSIONS:]
            return self.sessions[-1]

    def watch(self, stop):
        while not stop.wait(POLL_SECONDS):
            with self.guard:
                if not self.clients:
                    continue  # nobody is looking, so the vault is left alone
            try:
                events = self.source.poll()
            except Exception as exc:  # one bad round must not end the live view
                print('Okuma hatası:', type(exc).__name__, file=sys.stderr)
                continue
            if events:
                with self.guard:
                    for client in self.clients:
                        client.put(events)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = SOCKET_TIMEOUT  # an idle or half-sent connection does not hold a thread for ever

    def log_message(self, *args):
        pass

    def reply(self, status, body=b'', kind='application/json', extra=()):
        self.send_response(status)
        for name, value in (*HEADERS, ('Content-Type', kind + '; charset=utf-8'), ('Content-Length', str(len(body))), *extra):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def json(self, value):
        self.reply(200 if value is not None else 404, json.dumps(value).encode())

    def session(self):
        name = f'canli_ag_{self.server.server_port}'
        for part in '; '.join(self.headers.get_all('Cookie') or []).split(';'):
            key, _, value = part.strip().partition('=')
            if key == name and any(hmac.compare_digest(value.encode(), known.encode()) for known in self.server.sessions):
                return True
        return False

    def do_GET(self):
        port, home = self.server.server_port, self.server.home
        url = urlsplit(self.path)
        query, site = parse_qs(url.query), self.headers.get('Sec-Fetch-Site', 'none')
        # The browser arrives at the login link from a local file, which counts as another site.
        login = url.path == '/' and 'token' in query and self.headers.get('Sec-Fetch-Mode', 'navigate') == 'navigate'
        if (self.headers.get_all('Host') not in ([f'127.0.0.1:{port}'], [f'localhost:{port}'])
                or not (login or site in ('none', 'same-origin'))):
            return self.reply(403)
        if login:
            cookie = self.server.open_session(query['token'][0])
            if cookie:
                # The first load after this page starts here, so the strict cookie goes with it.
                return self.reply(200, HOP.format(home).encode(), 'text/html', (
                    ('Set-Cookie', f'canli_ag_{port}={cookie}; HttpOnly; SameSite=Strict; Path={home}'),))
        if not url.path.startswith(home) or not self.session():
            return self.reply(401, LOCKED.encode(), 'text/html')
        path, source = unquote(url.path[len(home):]), self.server.source
        answers = {'api/graph': source.graph, 'api/history': source.history, 'api/note': lambda: source.text(query.get('id', [''])[0])}
        if path in answers:
            try:
                value = answers[path]()
            except OSError:
                return self.reply(503)  # the vault is out of reach
            return self.json(value)
        if path == 'api/live':
            return self.live()
        if path not in PAGES:
            return self.reply(404)
        self.reply(200, PAGES[path].read_bytes(), TYPES[PAGES[path].suffix])

    def live(self):
        inbox = queue.Queue()
        with self.server.guard:
            if not self.server.clients:
                try:
                    self.server.source.poll()  # what happened while nobody was looking comes with the history
                except OSError:
                    pass  # the vault is out of reach; the page asks again until it is back
            self.server.clients.add(inbox)
        self.close_connection = True
        try:
            self.send_response(200)
            for name, value in (*HEADERS, ('Content-Type', 'text/event-stream; charset=utf-8'), ('Connection', 'close')):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(b': hazir\n\n')
            while True:
                try:
                    data = f'data: {json.dumps(inbox.get(timeout=15))}\n\n'
                except queue.Empty:
                    data = ': bekliyor\n\n'
                self.wfile.write(data.encode())
                self.wfile.flush()
        except OSError:
            pass  # the page was closed
        finally:
            with self.server.guard:
                self.server.clients.discard(inbox)


def make_server(source, port):
    return Server(('127.0.0.1', port), source)


def find_state(vault, given=None):
    """The state folder `beyin.py` itself would use for this vault on this computer."""
    from beyin_v3 import default_state, resolve_state
    if given is not None:
        return given.expanduser().resolve()
    try:
        pin = json.loads((vault / '.beyin-runtime.json').read_text(encoding='utf-8-sig'))['state']
    except (OSError, ValueError, KeyError, TypeError):
        pin = None
    if isinstance(pin, str) and pin and Path(pin).expanduser().is_absolute():
        return resolve_state(vault, Path(pin))
    return default_state(vault)


class Door:
    """Opens the page. The login link goes to the browser through a private file, not through the command
    line, which other local users can read on Linux."""

    def __init__(self, server, browser):
        self.server, self.browser = server, browser
        self.folder = Path(tempfile.mkdtemp(prefix='canli-ag-')) if browser else None

    def open(self):
        link = self.server.login_link()
        if not self.browser:
            print('Tek kullanımlık giriş bağlantısı:', link, flush=True)
            return
        page = self.folder / 'ac.html'
        page.write_text(HOP.format(link), encoding='utf-8')
        webbrowser.open(page.as_uri())

    def reopen_on_enter(self):
        try:
            while os.read(0, 1024):  # not sys.stdin: a thread waiting in it breaks the exit with Ctrl+C
                self.open()
        except OSError:
            pass

    def close(self):
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description='Beyin kasasının canlı 3B ağı (yalnız okur, yalnız bu bilgisayar).')
    parser.add_argument('--vault', type=Path, required=True, help='Kasa klasörü')
    parser.add_argument('--state', type=Path, help='Varsayılan: beyin.py ile aynı durum klasörü')
    parser.add_argument('--port', type=int, default=PORT, help=f'Varsayılan: {PORT}')
    parser.add_argument('--no-browser', action='store_true', help='Tarayıcıyı açma, giriş bağlantısını yazdır')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('--port 1024 ile 65535 arasında olmalı')
    vault = args.vault.expanduser().resolve()
    if not vault.is_dir():
        parser.error(f'Kasa bulunamadı: {vault}')
    _core(vault)
    state = find_state(vault, args.state)
    if not (state / 'memory.sqlite3').is_file():  # without it the exclusion list would be missed too
        parser.error(f'Beyin dizini bulunamadı: {state}. Kasada "beyin.py sync" çalıştır ya da --state yolunu denetle')
    try:
        server = make_server(Source(vault, state), args.port)
    except OSError:
        parser.error(f'{args.port} portu dolu. Ağ zaten açıksa onun penceresinde Enter\'a bas; değilse --port ile başka bir port ver')
    stop, door = threading.Event(), Door(server, not args.no_browser)
    threading.Thread(target=server.watch, args=(stop,), daemon=True).start()
    print(f'Canlı ağ açık: http://127.0.0.1:{args.port}  (yeniden açmak için Enter, kapatmak için Ctrl+C)', flush=True)
    try:
        door.open()
        threading.Thread(target=door.reopen_on_enter, daemon=True).start()
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
        door.close()


if __name__ == '__main__':
    main()
