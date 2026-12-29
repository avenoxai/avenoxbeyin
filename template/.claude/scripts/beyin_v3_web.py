#!/usr/bin/env python3
"""Opt-in loopback UI. Reads follow MemoryStore visibility. Writes use the vault CLI and its locks."""
import sys
if __name__ == '__main__' and sys.path and not getattr(sys.flags, 'safe_path', False):
    # Load only this vault's guard before any imports from the scripts folder.
    _folder = sys.path.pop(0)
    try:
        guard = type(sys)('beyin_v3_import_guard')
        guard.__file__ = __import__('os').path.join(_folder, 'beyin_v3_import_guard.py')
        with open(guard.__file__, 'rb') as source:
            exec(compile(source.read(), guard.__file__, 'exec', dont_inherit=True), guard.__dict__)
        if guard.protect(_folder) is True:
            sys.modules['beyin_v3_import_guard'] = guard
            sys.path.insert(0, _folder)
        else:
            sys.path.append(_folder)
    except Exception:
        sys.path.append(_folder)
import argparse
from collections import Counter
from contextlib import suppress
import errno
import hashlib
import hmac
import html
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import webbrowser

try:
    from beyin_v3_files import write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)
from beyin_v3_http import BodyError, LocalHandler, LocalHTTPServer, connection_cap
import beyin_v3_releases as releases
import beyin_v3_web_ui as ui

HOST = '127.0.0.1'
PORTS = tuple(range(7373, 7394))
IDLE_SECONDS = 30 * 60
MAX_BODY = 64 * 1024
# A whole request (request line, headers, body) must arrive within this many seconds, however
# slowly its bytes drip in; a browser on this computer sends it at once.
REQUEST_SECONDS = 10
MAX_SESSIONS = 16
MAX_TASKS = 500
MAX_RECORD_CHARS = 20000
SEARCH_LIMIT = 20
RECEIPT_DAYS = 14
RECEIPT_LIMIT = 30
SESSION_VARIABLES = ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'PI_SESSION_ID',
                     'CODEX_THREAD_ID', 'OPENCODE_SESSION_ID')
RUNNING = 'running.json'
LAUNCH_FILES = 'ac-*.html'
LINUX = sys.platform.startswith('linux')
PROOF_LABEL = b'beyin-web-kimlik\0'
LAUNCH_HOP = ('<!DOCTYPE html>\n<html lang="tr"><head><meta charset="utf-8">'
              '<meta http-equiv="refresh" content="0;url={app}"><title>Beyin</title></head>'
              '<body><p><a href="{app}">Beyin web görünümüne geç</a></p></body></html>\n')

SECURITY_HEADERS = (
    ('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"),
    ('X-Frame-Options', 'DENY'),
    ('Referrer-Policy', 'no-referrer'),
    ('Cross-Origin-Resource-Policy', 'same-origin'),
    ('Cross-Origin-Opener-Policy', 'same-origin'),
)
STATIC = {
    '/app.css': ('text/css; charset=utf-8', ui.APP_CSS),
    '/app.js': ('text/javascript; charset=utf-8', ui.APP_JS),
}


class WebError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def load_cli():
    here = Path(__file__).resolve().parent
    for path in (here / 'beyin_v3_cli.py', here.parents[2] / 'scripts' / 'beyin_v3.py'):
        if path.is_file():
            spec = importlib.util.spec_from_file_location('beyin_web_cli', path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise RuntimeError('Beyin CLI bulunamadı')


def _line(value, limit):
    if value is None:
        return ''
    if not isinstance(value, str):
        raise WebError(400, 'Metin alanı bekleniyordu')
    return unicodedata.normalize('NFC', ' '.join(value.split()))[:limit]


def _slug(text):
    folded = unicodedata.normalize('NFKD', text.replace('ı', 'i').replace('İ', 'I'))
    folded = ''.join(char for char in folded if not unicodedata.combining(char)).lower()
    return re.sub(r'[^a-z0-9]+', '-', folded).strip('-')[:48].strip('-') or 'gorev'


def _title(record):
    title = record.get('title')
    if isinstance(title, str) and title.strip():
        return title.strip()[:200]
    from beyin_v3 import _naming_lines
    from beyin_v3_passage import _heading
    for line in _naming_lines(str(record.get('text') or '')):
        heading = _heading(line)
        line = heading[1] if heading else line
        if line:
            return line[:200]
    return Path(str(record.get('source') or '')).stem[:200]


_TURKISH_FOLD = str.maketrans('ıİğĞüÜşŞöÖçÇ', 'iigguussoocc')


def _snippet(text, query, width=240):
    text = unicodedata.normalize('NFC', ' '.join(str(text or '').split()))
    folded = text.translate(_TURKISH_FOLD)
    query = ' '.join(unicodedata.normalize('NFC', query).split())
    words = [word for word in re.findall(r'\w+', query) if len(word) >= 2]
    match = None
    for word in (query, *sorted(words, key=len, reverse=True)):  # the whole date before its year
        # The fold is 1-to-1 and str.lower() is not ('İ'), so match offsets stay aligned with text.
        match = re.search(re.escape(word.translate(_TURKISH_FOLD)), folded, re.IGNORECASE)
        if match:
            break
    start = max(0, match.start() - width // 3) if match else 0
    start = min(start, max(0, len(text) - width))
    piece = text[start:start + width]
    return ('…' if start else '') + piece + ('…' if start + width < len(text) else '')


def _text(value):
    return value if isinstance(value, str) else None


def _due(record):
    return _text(record.get('due_at', record.get('due')))


def _is_open_task(record):
    from beyin_v3 import CLOSED_TASK_STATUSES, RETIRED_STATUSES, _status_word
    import beyin_v3_triage
    closed_by_body = getattr(beyin_v3_triage, '_closed_by_body', lambda lines, closed: False)  # an older one
    word, closed = _status_word(record), CLOSED_TASK_STATUSES | RETIRED_STATUSES
    # As in triage: a line in the text closes only a task whose own status is empty or `open`.
    return not (word in closed or word in ('', 'open')
                and closed_by_body(str(record.get('text') or '').splitlines(), closed))


def task_view(record):
    from beyin_v3 import _status_value, _status_word
    from beyin_v3_sync import TASK_STATUSES
    word = _status_word(record)
    priority = record.get('priority')
    return {
        'id': record['id'], 'baslik': _title(record),
        'durum': word if word in TASK_STATUSES else _text(_status_value(record)),
        'acik': _is_open_task(record),
        'proje': _text(record.get('project')), 'sorumlu': _text(record.get('owner')),
        'oncelik': None if priority is None or isinstance(priority, (dict, list)) else str(priority)[:40],
        'bitis': _due(record), 'revizyon': record.get('revision'),
        'kaynak': record.get('source'), 'guncelleme': _text(record.get('updated_at')),
        'kati': record.get('completion_contract') == 'strict',
        'ozet': ' '.join(str(record.get('text') or '').split())[:280],
    }


class Core:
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
        try:
            return (self.vault / '.beyin-version').read_text(encoding='utf-8-sig').strip()[:40] or None
        except (OSError, UnicodeDecodeError):
            return None

    def runtime_changed(self):
        return releases.pending_transaction(self.state) or self.version() != self.started_version

    def run(self, *arguments):
        """Hide agent session IDs during a human command. work_lock serializes this environment change."""
        sessions = {name: os.environ.pop(name) for name in SESSION_VARIABLES if name in os.environ}
        try:
            result, code = self.cli.main(['--vault', str(self.vault), '--state', str(self.state), *arguments],
                                         return_result=True, outside_check=False)
        finally:
            os.environ.update(sessions)
        if code:
            error = result if isinstance(result, dict) else {}
            name, message = str(error.get('error') or ''), str(error.get('message') or 'işlem tamamlanamadı')
            status = 409 if 'Conflict' in name else 400 if name in ('ValueError', 'KeyError', 'SystemExit') else 500
            raise WebError(status, message[:400])
        return result

    def run_json(self, command, payload):
        directory = self.state / 'web'
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle, name = tempfile.mkstemp(prefix='istek-', suffix='.json', dir=directory)
        try:
            with os.fdopen(handle, 'w', encoding='utf-8') as stream:
                json.dump(payload, stream, ensure_ascii=False)
            return self.run(command, '--file', name)
        finally:
            with suppress(OSError):
                os.unlink(name)

    def store(self):
        try:
            return self.engine.MemoryStore(self.state, self.vault, read_only=True)
        except ValueError:
            raise WebError(503, 'Dizin henüz hazır değil; önce Eşitle düğmesini kullan ya da beyin.py sync çalıştır.')

    @staticmethod
    def _row(store, ident):
        with store._connect() as db:
            row = db.execute('SELECT payload FROM records WHERE id=?', (ident,)).fetchone()
        return json.loads(row[0]) if row else None

    def _eligible(self, store, records):
        from beyin_v3_index import exclusions, path_excluded, root_keys
        keys, report = exclusions(self.state, self.vault)
        roots = root_keys(report)
        return store._eligible('internal', records=[r for r in records if not path_excluded(r['source'], keys, roots)])

    def _visible(self, ident):
        """The record only when retrieval itself would deliver it: never a private or stale one."""
        store = self.store()
        record = self._row(store, ident) if isinstance(ident, str) else None
        eligible, _ = self._eligible(store, [record]) if record else ([], 0)
        return record if eligible and record['id'] not in store._superseded_ids() else None

    def _redactor(self):
        """Return a text redactor when secret filtering is enabled (or preferences cannot be read)."""
        try:
            from beyin_v3_preferences import read as read_preferences
            enabled = bool(read_preferences(self.vault)['secret_filter'])
        except (ImportError, OSError, ValueError):
            enabled = True
        if not enabled:
            return lambda value: value
        from beyin_v3_secrets import redact
        return lambda value: redact(value, self.state, preserve_status=True)[0] if isinstance(value, str) and value else value

    @staticmethod
    def _screen_record(record, mask):
        screened = dict(record)
        for key in ('title', 'text', 'project', 'owner', 'priority', 'due_at', 'due'):
            if isinstance(screened.get(key), str):
                screened[key] = mask(screened[key])
        return screened

    def tasks(self):
        store = self.store()
        records = store._records()
        superseded = store._superseded_ids(records)
        is_form = getattr(self.engine, 'is_task_form', lambda record: False)  # an older core
        tasks = [record for record in records if record.get('kind') == 'task' and record['id'] not in superseded
                 and not is_form(record)]
        eligible, stale = self._eligible(store, tasks)
        mask = self._redactor()
        eligible = [self._screen_record(r, mask) for r in eligible]
        from beyin_v3 import _status_word
        from beyin_v3_index import turkish_order
        order = {status: index for index, status in enumerate(self.statuses)}
        # Cut closed tasks before open ones, including open tasks with a custom status, and among the
        # open ones those without a near date: the home page takes its next tasks from this list.
        eligible.sort(key=lambda r: (not _is_open_task(r), _due(r) or '9999',
                                     order.get(_status_word(r), len(order)), turkish_order(_title(r))))
        open_counts = Counter(_status_word(r) for r in eligible if _is_open_task(r))
        return {'gorevler': [task_view(r) for r in eligible[:MAX_TASKS]], 'toplam': len(eligible),
                'acik_sayilari': {'toplam': open_counts.total(), 'aktif': open_counts['active'],
                                 'engellenmis': open_counts['blocked']},
                'kisaltildi': len(eligible) > MAX_TASKS, 'eski': stale, 'durumlar': list(self.statuses)}

    def search(self, query):
        query = _line(query, 200)
        if len(query) < 2:
            return {'sonuclar': []}
        store = self.store()
        # More than are shown: notes of a folder excluded since the last sync drop out here.
        found, _ = self._eligible(store, store.candidates(query, audience='internal', limit=128))
        mask = self._redactor()
        found = [self._screen_record(r, mask) for r in found[:SEARCH_LIMIT]]
        return {'sonuclar': [{'id': r['id'], 'baslik': _title(r), 'kaynak': r.get('source'),
                              'tur': _text(r.get('kind')), 'durum': _text(r.get('status')),
                              'ozet': _snippet(r.get('text'), query)} for r in found]}

    def record(self, ident):
        record = self._visible(ident)
        if not record:
            raise WebError(404, 'Kayıt bulunamadı ya da bu görünümde gösterilmiyor')
        record = self._screen_record(record, self._redactor())
        text = str(record.get('text') or '')
        return {'id': record['id'], 'baslik': _title(record), 'kaynak': record.get('source'),
                'tur': _text(record.get('kind')), 'metin': text[:MAX_RECORD_CHARS],
                'kisaltildi': len(text) > MAX_RECORD_CHARS}

    def receipts(self):
        store = self.store()
        from beyin_v3_projections import recent_receipts
        from beyin_v3_recap import source_filter
        from beyin_v3_source_paths import EXCLUDED_DIRS
        try:
            allowed = source_filter(self.vault, self.state, index_walk_skips=EXCLUDED_DIRS)
        except (ValueError, RecursionError) as exc:
            raise WebError(503, 'Dizin gizlilik ayarları okunamadı.') from exc
        with store._connect() as db:
            result = recent_receipts(db, days=RECEIPT_DAYS, limit=RECEIPT_LIMIT, vault=self.vault,
                                     source_allowed=allowed)
        mask = self._redactor()
        items = [{'zaman': item.get('created_at'), 'ozet': mask(str(item.get('summary') or ''))[:2000],
                  'ozet_gizli': bool(item.get('summary_withheld')), 'kaynaklar': list(item.get('refs') or [])[:20],
                  'gizlenen': item.get('refs_withheld') or {}} for item in result.get('items', [])]
        return {'makbuzlar': items, 'toplam': result.get('total', 0), 'gun': RECEIPT_DAYS}

    def review(self):
        triage_res = self.run('triage')
        store = self.store()
        records = store._records()
        superseded = store._superseded_ids(records)
        eligible, _ = self._eligible(store, records)
        eligible = [record for record in eligible if record['id'] not in superseded]
        by_source = {record['source']: record['id'] for record in eligible if record.get('source')}
        mask = self._redactor()

        def with_preview(rows):
            out = []
            for row in rows:
                item = dict(row, record_id=by_source[row['path']]) if row.get('path') in by_source else dict(row)
                if isinstance(item.get('title'), str):
                    item['title'] = mask(item['title'])
                out.append(item)
            return out

        from beyin_v3 import _status_value  # `durum` stands in for a missing status, as in the core
        drafts = [r for r in eligible
                  if str(_status_value(r) or '').strip().casefold() in ('taslak', 'draft', 'proposed')]
        drafts.sort(key=lambda r: str(r.get('created_at') or r.get('updated_at') or '9999'))
        taslaklar = [{
            'id': r['id'],
            'baslik': _title(self._screen_record(r, mask)),
            'kaynak': r.get('source'),
            'durum': _text(_status_value(r)),
            'tarih': _text(r.get('created_at') or r.get('updated_at')),
        } for r in drafts]
        tasks = triage_res.get('tasks') or {}
        threads = triage_res.get('threads') or {}
        return {
            'inbox': triage_res.get('inbox'),
            'bayat_konular': with_preview(threads.get('stale_threads', [])),
            'tarihsiz_konular': with_preview(threads.get('undated_threads', [])),
            'gorevler': dict(tasks, stale_tasks=with_preview(tasks.get('stale_tasks', [])),
                             undated_tasks=with_preview(sorted(tasks.get('undated_tasks', []),
                                                               key=lambda row: row['path']))),
            'taslaklar': taslaklar,
        }

    def doctor(self):
        result = self.run('doctor')
        hygiene = result.get('companion_hygiene') if isinstance(result.get('companion_hygiene'), dict) else {}
        updates = result.get('updates') if isinstance(result.get('updates'), dict) else {}
        completion = result.get('task_completion') if isinstance(result.get('task_completion'), dict) else {}
        return {'durum': _text(result.get('status')), 'bekleyen_olay': result.get('pending_events'),
                'ayiklanan_gizli': result.get('secrets_redacted'), 'guncelleme': _text(updates.get('status')),
                'otomatik_model': bool(result.get('automatic_model_calls')),
                'kati_gorev_sorunu': completion.get('strict_issue_count', 0),
                'hafiza': {'durum': _text(hygiene.get('status')), 'asan': list(hygiene.get('over_limit') or [])}}

    def usage_panel(self):
        """Only report how to launch an installed extra. Never run it or read its data."""
        import shlex
        from beyin_v3_web_inventory import safe_entry
        installed = self.vault / 'scripts/kullanim-paneli'
        files = ('panel.py', 'usage.py', 'jev.py', 'static/panel.css', 'static/panel.js')
        for folder in (installed, self.vault / 'extras/kullanim-paneli'):
            if all(safe_entry(self.vault, folder / name) for name in files):
                break
        else:
            return {'kurulu': False, 'hedef': str(installed)}
        if self.state.is_relative_to(self.vault):
            raise WebError(400, 'Kullanım ambarı için kasa dışında bir state klasörü gerekli.')
        args = [sys.executable, '-I', str(folder / 'panel.py'), 'ac', '--state', str(self.state)]
        if os.name == 'nt':
            from beyin_v3_launchers import _powershell_literal
            command = '& ' + ' '.join(_powershell_literal(arg) for arg in args)
        else:
            command = shlex.join(args)
        return {'kurulu': True, 'komut': command, 'kabuk': 'PowerShell' if os.name == 'nt' else 'Terminal',
                'ambar': str(self.state / 'kullanim-paneli.sqlite3')}

    def inventory(self):
        from beyin_v3_web_inventory import inventory
        return inventory(self.vault, self.state)

    def inventory_preview(self, selected):
        from beyin_v3_web_inventory import preview
        return {'metin': preview(self.vault, self.state, selected)}

    def inventory_links(self):
        from beyin_v3_lint import lint_vault
        result = lint_vault(self.vault, state=self.state)
        return {'taranan': result['scanned_files_count'], 'kirik': result['broken_links_count']}

    def memory(self):
        result = self.run('companion-compact', '--dry-run')
        files = []
        for name, entry in sorted((result.get('files') or {}).items()):
            if isinstance(entry, dict):
                files.append({'ad': name, 'karakter': entry.get('chars'), 'sinir': entry.get('limit'),
                              'durum': _text(entry.get('status')), 'tasinacak': entry.get('moved_chars')})
        return {'durum': _text(result.get('status')), 'dizin': _text(result.get('directory')), 'dosyalar': files,
                'neden': _text(result.get('reason'))}

    def create_task(self, data):
        title = _line(data.get('baslik'), 160)
        owner = _line(data.get('sorumlu'), 80)
        project = _line(data.get('proje'), 80)
        body = data.get('aciklama')
        if body is not None and not isinstance(body, str):
            raise WebError(400, 'Açıklama metin olmalı')
        body = unicodedata.normalize('NFC', (body or '').strip())[:4000] or title
        status = data.get('durum') or 'inbox'
        if not title or not owner:
            raise WebError(400, 'Başlık ve sorumlu gerekli')
        if status not in self.statuses:
            raise WebError(400, 'Geçersiz durum')
        if body.lstrip().startswith('---'):
            raise WebError(400, 'Açıklama --- ile başlayamaz')
        stamp = time.strftime('%Y%m%d')
        suffix = secrets.token_hex(3)
        metadata = {'id': f'web-{stamp}-{suffix}', 'title': title, 'status': status, 'owner': owner}
        if project:
            metadata['project'] = project
        source = f'tasks/{_slug(title)}-{suffix}.md'
        record = self.run_json('task-create', {'source': source, 'text': body, 'metadata': metadata})
        return {'durum': 'olusturuldu', 'gorev': task_view(self._screen_record(record, self._redactor()))}

    def set_status(self, data):
        ident, revision, status = data.get('id'), data.get('revizyon'), data.get('durum')
        if type(revision) is not int or status not in self.statuses:
            raise WebError(400, 'Görev, revizyon ve geçerli durum gerekli')
        if (self._visible(ident) or {}).get('kind') != 'task':
            raise WebError(404, 'Görev bulunamadı ya da bu görünümde gösterilmiyor')
        record = self.run_json('task-update', {'id': ident, 'expected_revision': revision, 'changes': {'status': status}})
        return {'durum': 'guncellendi', 'gorev': task_view(self._screen_record(record, self._redactor()))}

    def sync(self):
        result = self.run('sync')
        return {'durum': _text(result.get('status')), 'dizinlenen': result.get('indexed'),
                'uyari': len(result.get('warnings') or []), 'cakisma': len(result.get('conflicts') or [])}

    def compact(self):
        result = self.run('companion-compact')
        moved = {name: entry.get('status') for name, entry in (result.get('files') or {}).items() if isinstance(entry, dict)}
        return {'durum': _text(result.get('status')), 'dosyalar': moved, 'neden': _text(result.get('reason'))}


class WebServer(LocalHTTPServer):
    """Read requests in parallel, serialize CLI work and session changes under work_lock."""

    def deadlines(self):
        return REQUEST_SECONDS, REQUEST_SECONDS

    def __init__(self, port, core, read_only=False):
        self.core = core
        self.read_only = bool(read_only)
        self.token = secrets.token_urlsafe(32)
        self.launch_token = secrets.token_urlsafe(32)
        # Browsers scope cookies by host and path, not by port.
        self.app_path = '/s/' + secrets.token_urlsafe(18) + '/'
        self.sessions = {}
        self.last_activity = time.monotonic()
        self.work_lock = threading.Lock()
        self.closing = False
        super().__init__((HOST, port), Handler, max_connections=connection_cap())
        self.port = self.server_port

    def touch(self):
        self.last_activity = time.monotonic()

    def idle_expired(self, now=None):
        return ((time.monotonic() if now is None else now) - self.last_activity) > IDLE_SECONDS

    def new_session(self):
        while len(self.sessions) >= MAX_SESSIONS:
            self.sessions.pop(next(iter(self.sessions)))
        cookie, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.sessions[cookie] = csrf
        return cookie

    def new_launch_token(self):
        self.launch_token = secrets.token_urlsafe(32)
        return self.launch_token

    def stop_soon(self):
        threading.Thread(target=self.shutdown, daemon=True).start()

    def server_close(self):
        try:
            with self.work_lock:
                self.closing = True
        except KeyboardInterrupt:  # a second Ctrl+C does not wait
            self.closing = True
        super().server_close()


class Handler(LocalHandler):
    server_version = 'BeyinWeb'
    sys_version = ''
    response_headers = LocalHandler.response_headers + SECURITY_HEADERS
    _working = False

    def handle_one_request(self):
        try:
            super().handle_one_request()
        finally:
            if self._working:
                self._working = False
                self.server.work_lock.release()

    def parse_request(self):
        """Finish reading the entire request before taking the lock, so slow clients never hold it."""
        if not super().parse_request():
            return False
        if self.command == 'POST':
            try:
                self.body = self.read_body(MAX_BODY)
            except BodyError as exc:
                self._fail(exc.status, 'İstek gövdesi çok büyük' if exc.status == 413 else 'Geçersiz istek gövdesi')
                return False
        self.server.work_lock.acquire()
        self._working = True
        return not self.server.closing

    def log_message(self, format, *args):
        pass  # a request line can carry the launch token

    def _send(self, status, text, content_type='application/json; charset=utf-8', headers=()):
        body = text.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, data):
        self._send(status, json.dumps(data, ensure_ascii=False))

    def _fail(self, status, message):
        self._json(status, {'hata': status, 'mesaj': message})

    def _guard(self, launch=False):
        local = {f'127.0.0.1:{self.server.port}', f'localhost:{self.server.port}'}
        hosts = self.headers.get_all('Host') or []
        if len(hosts) != 1 or hosts[0].strip().lower() not in local:
            self._fail(403, 'Bu sunucu yalnız kendi yerel adresinden kullanılabilir')
            return False
        origin = self.headers.get('Origin')
        site = self.headers.get('Sec-Fetch-Site')
        self.cross_site = site is not None and site.strip().lower() not in ('same-origin', 'none')
        # Only the top-level page load from the private launch file may cross sites.
        navigation = (launch and (self.headers.get('Sec-Fetch-Mode') or '').strip().lower() == 'navigate'
                      and (self.headers.get('Sec-Fetch-Dest') or '').strip().lower() == 'document')
        if ((origin is not None and origin.strip().lower() not in {'http://' + a for a in local})
                or (self.cross_site and not navigation)):
            self._fail(403, 'Başka bir siteden gelen istek reddedildi')
            return False
        return True

    def _app_request(self, path):
        """An old tab still reaches the page, but only this server’s random prefix can carry a session."""
        prefix = re.match('/s/[^/]+(?=/)', path)
        if not prefix:
            return path, None
        path = path[prefix.end():]
        if prefix[0] + '/' != self.server.app_path:
            return path, None
        name = f'beyin_web_{self.server.port}'
        for header in self.headers.get_all('Cookie') or []:
            for part in header.split(';'):
                key, _, value = part.strip().partition('=')
                if key == name and value:
                    for known in list(self.server.sessions):
                        if hmac.compare_digest(known.encode(), value.encode()):
                            return path, known
        return path, None

    def _runtime_changed(self):
        """Never serve the CLI and engine of one version against another version's files."""
        if not self.server.core.runtime_changed():
            return False
        self._fail(409, 'Beyin güncellendi ya da geri alındı; web görünümü kapanıyor. '
                        'İşlem yarım kaldıysa beyin.py recover çalıştırın. Yeniden açmak için: beyin.py web ac')
        self.server.stop_soon()
        return True

    def _bearer(self):
        value = self.headers.get('Authorization', '')
        return value.startswith('Bearer ') and hmac.compare_digest(value[7:].encode(), self.server.token.encode())

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        token = urllib.parse.parse_qs(url.query).get('token', [''])[0] if url.path == '/' else ''
        if not self._guard(bool(token)):
            return
        if url.path in STATIC:
            content_type, text = STATIC[url.path]
            return self._send(200, text, content_type)
        path, session = self._app_request(url.path)
        if path == '/':
            return self._page(token, session)
        if not path.startswith('/api/'):
            return self._fail(404, 'Bulunamadı')
        if url.path == '/api/kimlik':  # before any credential: the server proves itself first
            nonce = urllib.parse.parse_qs(url.query).get('n', [''])[0]
            if not 16 <= len(nonce) <= 128:
                return self._fail(400, 'Geçersiz kimlik sorusu')
            if self._runtime_changed():  # an update left this one behind: it stops, so it is not running
                return
            return self._json(200, {'kanit': server_proof(self.server.token, nonce)})
        if not (session or self._bearer()):
            return self._fail(401, 'Oturum yok; beyin.py web ac ile yeniden aç')
        if self._runtime_changed():
            return
        if session:  # `web durum` from a terminal is not use of the page
            self.server.touch()
        core, query = self.server.core, urllib.parse.parse_qs(url.query)
        routes = {
            '/api/durum': lambda: {'surum': core.version(), 'kasa': core.vault.name, 'salt_okunur': self.server.read_only,
                                   'bosta_kapanma_dk': IDLE_SECONDS // 60},
            '/api/doktor': core.doctor,
            '/api/gorevler': core.tasks,
            '/api/ara': lambda: core.search(query.get('q', [''])[0]),
            '/api/kayit': lambda: core.record(query.get('id', [''])[0]),
            '/api/makbuzlar': core.receipts,
            '/api/hafiza': core.memory,
            '/api/envanter': core.inventory,
            '/api/kullanim': core.usage_panel,
            '/api/envanter/onizle': lambda: core.inventory_preview(query.get('yol', [''])[0]),
            '/api/envanter/baglantilar': core.inventory_links,
            '/api/gozden-gecir': core.review,
        }
        self._route(routes.get(path))

    def _page(self, token, session):
        launch = self.server.launch_token
        html_type = 'text/html; charset=utf-8'
        if token and launch and hmac.compare_digest(token.encode(), launch.encode()):
            self.server.launch_token = None
            clear_launch_files(self.server.core.state)  # every token they hold is spent now
            cookie = self.server.new_session()
            self.server.touch()
            app = self.server.app_path
            set_cookie = ('Set-Cookie', f'beyin_web_{self.server.port}={cookie}; HttpOnly; SameSite=Strict; Path={app}')
            if self.cross_site:
                # A redirect here would leave the Strict cookie behind.
                return self._send(200, LAUNCH_HOP.format(app=app), html_type, (set_cookie,))
            return self._send(303, '', 'text/plain; charset=utf-8', (set_cookie, ('Location', app)))
        if token or not session:
            return self._send(401, ui.unlock_page(bool(token)), html_type)
        self.server.touch()
        page = ui.index_page(self.server.sessions[session], self.server.read_only)
        self._send(200, page, html_type)

    def _route(self, handler, *arguments):
        if handler is None:
            return self._fail(404, 'Bulunamadı')
        try:
            self._json(200, handler(*arguments))
        except WebError as exc:
            self._fail(exc.status, exc.message)
        except Exception as exc:  # the page shows a short reason; nothing else leaves the process
            self._fail(500, (type(exc).__name__ + ': ' + str(exc))[:300])

    def _stop(self):
        self._json(200, {'durum': 'kapaniyor'})
        self.server.stop_soon()

    def do_POST(self):
        if not self._guard():
            return
        path = urllib.parse.urlsplit(self.path).path
        if self._bearer() and self.headers.get('Origin') is None:
            if path == '/api/kapat':
                return self._stop()
            if path == '/api/ac':
                if self._runtime_changed():  # never hand the browser a page that shuts down at once
                    return
                return self._json(200, {'token': self.server.new_launch_token()})
        path, session = self._app_request(path)
        if not session:
            return self._fail(401, 'Oturum yok; beyin.py web ac ile yeniden aç')
        if self.headers.get('Origin') is None:
            return self._fail(403, 'Yazma isteği kaynak (Origin) başlığı taşımalı')
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            return self._fail(415, 'Yazma isteği JSON olmalı')
        if not hmac.compare_digest(self.headers.get('X-Beyin-CSRF', '').encode(), self.server.sessions[session].encode()):
            return self._fail(403, 'CSRF belirteci geçersiz; sayfayı yenile')
        try:
            data = json.loads(self.body.decode('utf-8') or '{}')
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return self._fail(400, 'İstek gövdesi bir JSON nesnesi olmalı')
        self.server.touch()
        if path == '/api/etkinlik':
            return self._json(200, {'durum': 'tamam'})
        if path == '/api/kapat':
            return self._stop()
        if self._runtime_changed():
            return
        core = self.server.core
        routes = {'/api/gorev': core.create_task, '/api/gorev/durum': core.set_status,
                  '/api/esitle': lambda _: core.sync(), '/api/hafiza/sikistir': lambda _: core.compact()}
        if path in routes and self.server.read_only:
            return self._fail(403, 'Sunucu salt okunur modda; yazma kapalı')
        self._route(routes.get(path), data)


def _running_path(state):
    return Path(state) / 'web' / RUNNING


def read_running(state):
    try:
        data = json.loads(_running_path(state).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    if (not isinstance(data, dict) or type(data.get('port')) is not int or not isinstance(data.get('token'), str)
            or not 0 < data['port'] < 65536):
        return None
    return data


def write_running(state, server):
    path = _running_path(state)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = {'schema': 1, 'port': server.port, 'pid': os.getpid(), 'token': server.token,
            'read_only': server.read_only, 'started_at': int(time.time())}
    write_file(path, json.dumps(data).encode('utf-8'), mode=0o600, durable=False)


def clear_running(state, token):
    current = read_running(state)
    if current is None or not hmac.compare_digest(current['token'].encode(), token.encode()):
        return
    with suppress(OSError):
        _running_path(state).unlink()


def server_proof(token, nonce):
    return hmac.new(token.encode('utf-8'), PROOF_LABEL + nonce.encode('utf-8'), hashlib.sha256).hexdigest()


def _launch_page(url):
    target = html.escape(url, quote=True)
    return ('<!DOCTYPE html>\n<html lang="tr"><head><meta charset="utf-8">'
            '<meta name="referrer" content="no-referrer">'
            f'<meta http-equiv="refresh" content="0;url={target}"><title>Beyin web görünümü</title></head>'
            f'<body><p>Beyin web görünümü açılıyor. Açılmazsa <a href="{target}" rel="noreferrer">bu bağlantıyı</a> '
            'kullanın.</p></body></html>\n')


def clear_launch_files(state):
    for path in (Path(state) / 'web').glob(LAUNCH_FILES):
        with suppress(OSError):
            path.unlink()


def write_launch_file(state, url):
    """Keep the one-time URL off the process command line and the redirect file private."""
    folder = Path(state) / 'web'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    clear_launch_files(state)
    path = folder / f'ac-{secrets.token_hex(8)}.html'
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(os.open(path, flags, 0o600), 'wb') as stream:
        stream.write(_launch_page(url).encode('utf-8'))
    return path.resolve().as_uri()


def _request(running, method, path, timeout=2.0, bearer=True):
    connection = http.client.HTTPConnection(HOST, running['port'], timeout=timeout)
    try:
        headers = {'Host': f"127.0.0.1:{running['port']}"}
        if bearer:  # only to a listener that proved it holds the token (server_state)
            headers['Authorization'] = 'Bearer ' + running['token']
        if method == 'POST':
            headers.update({'Content-Type': 'application/json', 'Content-Length': '2'})
        connection.request(method, path, body=b'{}' if method == 'POST' else None, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def _proven(running):
    nonce = secrets.token_urlsafe(24)
    status, body = _request(running, 'GET', '/api/kimlik?n=' + nonce, bearer=False)
    if status == 503:
        raise BlockingIOError('Web görünümü meşgul')
    try:
        proof = json.loads(body).get('kanit') if status == 200 else None
    except (ValueError, AttributeError):
        proof = None
    return isinstance(proof, str) and hmac.compare_digest(proof.encode(), server_proof(running['token'], nonce).encode())


# A full listen backlog resets new connections on macOS instead of queueing them.
_BUSY_ERRORS = (BlockingIOError, TimeoutError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError)


def server_state(running):
    """A live owner with a slow or reset connection may be busy. Only a valid proof means running."""
    if not _owner_alive(running):
        return 'dead'  # never ask a port whose writer is gone: another program may hold it now
    try:  # one probe: each extra connection would wait in the single-threaded server's queue
        return 'running' if _proven(running) else 'dead'
    except _BUSY_ERRORS:  # connect or read: indeterminate, and the record's process lives
        return 'busy'
    except OSError as exc:  # on macOS a reset that lands while the socket is set up reads EINVAL
        return 'busy' if exc.errno == errno.EINVAL else 'dead'
    except http.client.HTTPException:
        return 'dead'


def _owner_alive(running):
    from beyin_v3_yakala import _agent_process_identity  # OS process table; never a signal
    try:
        return _agent_process_identity(running.get('pid')) is not None
    except OSError:
        return True


def _busy_message(running):
    return (f"Web görünümü meşgul (port {running['port']}): bir istek sürüyor. Biraz sonra tekrar deneyin "
            'ya da terminalindeki sunucuyu Ctrl+C ile kapatın.')


def launch_url(running):
    status, body = _request(running, 'POST', '/api/ac')
    if status != 200:
        raise WebError(status, 'Web görünümü için yeni açılış bağlantısı alınamadı')
    try:
        token = json.loads(body).get('token')
    except (ValueError, TypeError):
        token = None
    if not isinstance(token, str) or not token:
        raise WebError(502, 'Web görünümü geçersiz açılış bağlantısı döndürdü')
    return f"http://127.0.0.1:{running['port']}/?token={token}"


def bind(core, port=None, read_only=False):
    candidates = (port,) if port else PORTS + (0,)
    last = None
    for candidate in candidates:
        try:
            return WebServer(candidate, core, read_only=read_only)
        except OSError as exc:
            last = exc
    raise WebError(409, f'Port kullanılamıyor: {port}' if port else 'Boş port bulunamadı') from last


def _launch_help(open_browser):
    manual = ('Yeni oturum için ayrı bir terminalde beyin.py web ac --no-browser --json çalıştırın. '
              'JSON adres alanı tek kullanımlık giriş bağlantısı içerir; paylaşmayın veya kaydetmeyin.')
    if not open_browser:
        return '\n' + manual
    if LINUX:
        # A snap browser (Ubuntu's default) reads no hidden folder under $HOME; a Windows browser under WSL
        # cannot open a file:///home address.
        return ('\nTarayıcı açılış dosyasına erişemezse (snap paketli tarayıcı ya da WSL içinden Windows tarayıcısı): '
                + manual)
    return ''


def serve(core, port=None, read_only=False, open_browser=True, as_json=False):
    running = read_running(core.state)
    current = server_state(running) if running else 'dead'
    if current == 'busy':
        raise WebError(409, _busy_message(running))  # a second server would orphan the first
    if current == 'running':
        if read_only and not running.get('read_only'):
            # The mode is fixed at start: reopening would hand out a write-enabled page.
            raise WebError(409, 'Yazma açık bir web görünümü çalışıyor; salt okunur açmak için önce beyin.py web durdur')
        url = launch_url(running)
        display_url = f'http://127.0.0.1:{running["port"]}/'  # text for a person never shows the token
        _say(as_json, {'durum': 'zaten_calisiyor', 'adres': url, 'salt_okunur': bool(running.get('read_only'))},
             'Web görünümü zaten çalışıyor: ' + display_url + _launch_help(open_browser))
        if open_browser:
            webbrowser.open(write_launch_file(core.state, url))
        return 0
    server = bind(core, port, read_only)
    try:
        write_running(core.state, server)
        url = f'http://127.0.0.1:{server.port}/?token={server.launch_token}'
        launch = write_launch_file(core.state, url) if open_browser else None
        display_url = f'http://127.0.0.1:{server.port}/'  # text for a person never shows the token
        _say(as_json, {'durum': 'basladi', 'adres': url, 'salt_okunur': server.read_only},
             '\n'.join(('Beyin web görünümü açıldı (yalnız bu bilgisayar).',
                         ('Tarayıcıda açılıyor: ' + display_url + ' (tek kullanımlık bağlantı, terminallerde gösterilmiyor)'
                          if open_browser else 'Tarayıcı açılmadı: ' + display_url) + _launch_help(open_browser),
                         'Mod: ' + ('salt okunur' if server.read_only else 'yazma açık (görev, eşitleme, sıkıştırma)'),
                         f'{IDLE_SECONDS // 60} dakika kullanılmazsa kapanır. Kapatmak için Ctrl+C ya da beyin.py web durdur.')))
    except BaseException:
        # A server that never got announced never serves: no open port, no stale running record.
        server.server_close()
        clear_running(core.state, server.token)
        clear_launch_files(core.state)
        raise
    if launch:
        webbrowser.open(launch)

    def watchdog():
        while not stopped.wait(15):
            if server.idle_expired():
                server.shutdown()
                return
    stopped = threading.Event()
    threading.Thread(target=watchdog, daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stopped.set()
        server.server_close()
        clear_running(core.state, server.token)
        clear_launch_files(core.state)
    if not as_json:
        _say(False, None, 'Web görünümü kapandı.')
    return 0


def status(state):
    running = read_running(state)
    current = server_state(running) if running else 'dead'
    if current == 'running':
        return {'durum': 'calisiyor', 'adres': f"http://127.0.0.1:{running['port']}/", 'port': running['port'],
                'salt_okunur': bool(running.get('read_only'))}
    if current == 'busy':
        return {'durum': 'mesgul', 'port': running['port']}
    return {'durum': 'calismiyor', 'eski_kayit': running is not None}


def stop(state):
    running = read_running(state)
    if not running:
        return {'durum': 'calismiyor'}
    current = server_state(running)
    if current == 'dead':
        clear_running(state, running['token'])
        return {'durum': 'calismiyor', 'eski_kayit_temizlendi': True}
    if current == 'running':
        with suppress(OSError, http.client.HTTPException):
            _request(running, 'POST', '/api/kapat')
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            record = read_running(state)
            if record is None or record['token'] != running['token']:
                return {'durum': 'durduruldu', 'port': running['port']}  # the server removed its own record
            if (current := server_state(running)) == 'dead':
                break
            time.sleep(0.1)
    if current == 'busy':
        return {'durum': 'mesgul', 'port': running['port']}  # live: keep its record
    if current == 'running':
        return {'durum': 'durdurulamadi', 'port': running['port']}
    clear_running(state, running['token'])
    return {'durum': 'durduruldu', 'port': running['port']}


def _human(result):
    state = result['durum']
    if state == 'calisiyor':
        return 'Web görünümü çalışıyor: ' + result['adres'] + (' (salt okunur)' if result.get('salt_okunur') else '')
    if state == 'durduruldu':
        return 'Web görünümü durduruldu.'
    if state == 'mesgul':
        return _busy_message(result)
    if state == 'durdurulamadi':
        return 'Web görünümü durdurulamadı (port ' + str(result['port']) + '); terminalindeki sunucuyu Ctrl+C ile kapat.'
    return 'Web görünümü çalışmıyor.' + (' Eski çalışma kaydı temizlendi.' if result.get('eski_kayit_temizlendi') else '')


def _say(as_json, data, text):
    print(json.dumps(data, ensure_ascii=True) if as_json else text, flush=True)


def _state_for(vault, cli):
    from beyin_v3_yakala import _runtime_pin  # bounded, never blocks on a pipe, accepts a BOM
    try:
        raw = _runtime_pin(vault).get('state')
    except (OSError, ValueError, AttributeError):
        raw = None
    if isinstance(raw, str) and raw and Path(raw).expanduser().is_absolute():
        return cli.resolve_state(vault, Path(raw))
    return cli.default_state(vault)


def main(argv=None, vault=None, state=None, cli=None):
    if hasattr(sys.stdout, 'reconfigure'):  # legacy Windows code pages, including --help
        sys.stdout.reconfigure(errors='replace')
    parser = argparse.ArgumentParser(prog='beyin.py web', description='İsteğe bağlı yerel web görünümü (yalnız 127.0.0.1)')
    parser.add_argument('--json', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--vault', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--state', type=Path, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest='komut')
    start = sub.add_parser('ac', help='Sunucuyu başlat ve tarayıcıda aç')
    start.add_argument('--port', type=int, help='Tercih edilen port (varsayılan 7373-7393 arası ilk boş port)')
    start.add_argument('--read-only', action='store_true', help='Salt okunur: görev, eşitleme ve sıkıştırma kapalı')
    start.add_argument('--no-browser', action='store_true', help='Tarayıcıyı açma; manuel tek kullanımlık giriş bağlantısı için --json ekle')
    sub.add_parser('durum', help='Çalışıyor mu?')
    sub.add_parser('durdur', help='Çalışan sunucuyu kapat')
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    port = getattr(args, 'port', None)
    if port is not None and not 1024 <= port <= 65535:
        parser.error('--port 1024 ile 65535 arasında olmalı')
    vault = vault or args.vault
    if vault is None or not Path(vault).expanduser().is_dir():
        parser.error('--vault mevcut bir klasör olmalı')
    vault = Path(vault).expanduser().resolve()
    try:
        starting = args.komut in (None, 'ac')
        if starting or (state is None and args.state is None):
            cli = cli or load_cli()
        state = Path(state or args.state or _state_for(vault, cli)).expanduser().resolve()
        if not starting:
            result = status(state) if args.komut == 'durum' else stop(state)
            _say(args.json, result, _human(result))
            return 1 if result['durum'] == 'durdurulamadi' or (args.komut == 'durdur' and result['durum'] == 'mesgul') else 0
        if state == vault or vault in state.parents:
            raise WebError(400, 'state klasörü vault dışında olmalı')
        core = Core(vault, state, cli)
        return serve(core, port=port, read_only=getattr(args, 'read_only', False),
                     open_browser=not getattr(args, 'no_browser', False), as_json=args.json)
    except WebError as exc:
        _say(args.json, {'durum': 'hata', 'mesaj': exc.message}, 'Hata: ' + exc.message)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
