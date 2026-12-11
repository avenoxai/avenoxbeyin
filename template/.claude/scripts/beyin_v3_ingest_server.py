"""Minimal, local-first HTTP ingest server for external/mobile captures.

Append-only, strictly private: accepts POST /ingest or /yakala into inbox.
Zero outbound data leakage: no vault files are ever served or read over HTTP.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hmac
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time
import unicodedata

MAX_PAYLOAD_BYTES = 1024 * 1024  # 1 MB
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
# A LAN or tailnet bind is guarded by the token alone: it must not be guessable.
MIN_LAN_TOKEN_LENGTH = 24
MIN_LAN_TOKEN_DISTINCT = 8
# Example values shipped in older docs; a copied example is a public token. Compared after
# _placeholder_key(), so case, separators and Turkish letters do not hide one.
PLACEHOLDER_TOKENS = ("cokgizliparolaniz",)
# Placeholders that are a known token only when they are the whole value (`Bearer <token>`).
PLACEHOLDER_WHOLE_TOKENS = ("token",)
# Failed Bearer attempts per client address before a lockout, the window that counts them,
# and the lockout itself. A credential is only counted when one was presented.
AUTH_FAILURE_LIMIT = 5
AUTH_FAILURE_WINDOW = 60.0
AUTH_LOCKOUT_SECONDS = 300.0
AUTH_TRACKED_CLIENTS = 1024
_now = time.monotonic
INBOX_CANDIDATES = ("000-Inbox", "📥 000-Inbox", "Inbox", "inbox", "Gelen Kutusu")


def _find_inbox_dir(vault: Path) -> Path:
    """Dynamically resolve preferred inbox directory inside vault."""
    vault = Path(vault).resolve()
    for candidate in INBOX_CANDIDATES:
        candidate_path = vault / candidate
        if candidate_path.is_symlink():
            continue
        if candidate_path.is_dir():
            return candidate_path
    target = vault / "000-Inbox"
    if target.is_symlink():
        raise ValueError("Inbox symlink is not allowed")
    target.mkdir(parents=True, exist_ok=True)
    return target


# Every character str.splitlines() treats as a line boundary; frontmatter readers split with it.
_LINE_BREAKS_RE = re.compile('[\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]+')


def _clean_yaml_str(value: str) -> str:
    """Sanitize strings for YAML frontmatter to prevent multiline or separator injection."""
    text = _LINE_BREAKS_RE.sub(' ', str(value or '')).strip()
    # JSON string escaping is a valid YAML quoted scalar, including backslashes.
    return json.dumps(text, ensure_ascii=False)


def _slugify(text: str, max_length: int = 40) -> str:
    text = unicodedata.normalize('NFKD', text)
    text = re.sub(r'[^\w\s-]', '', text).strip().lower()
    text = re.sub(r'[-\s]+', '-', text)
    return text[:max_length].strip('-') or 'not'


def save_capture(vault: Path, data: dict | str, now: datetime | None = None) -> tuple[Path, int]:
    """Save an incoming capture append-only into vault inbox."""
    vault = Path(vault).resolve()
    inbox_dir = _find_inbox_dir(vault)

    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d-%H%M%S")

    if isinstance(data, str):
        text = data.strip()
        first_line = text.splitlines()[0][:60] if text else "Mobil Not"
        title = first_line.lstrip("# \t")
        url = None
        tags = ["mobil", "yakalama"]
        source = "mobile-ingest"
    else:
        text = str(data.get("text", "")).strip()
        title = str(data.get("title", "")).strip()
        if not title:
            first_line = text.splitlines()[0][:60] if text else "Mobil Not"
            title = first_line.lstrip("# \t")
        title = _LINE_BREAKS_RE.sub(' ', title)
        url = data.get("url")
        tags = data.get("tags") or ["mobil", "yakalama"]
        source = data.get("source") or "mobile-ingest"

    slug = _slugify(title)
    filename = f"{stamp}-{slug}.md"
    # Build Markdown document with untrusted: true marker for V3 trust model.
    # The trust lines come before every client-supplied field.
    lines = [
        "---",
        "untrusted: true",
        "trust: untrusted",
        f"created_at: {now.isoformat()}",
        f"source: {_clean_yaml_str(source)}",
    ]
    if url:
        lines.append(f"url: {_clean_yaml_str(url)}")
    if tags:
        if isinstance(tags, list):
            lines.append("tags:")
            for t in tags:
                clean_tag = _slugify(str(t), max_length=30)
                if clean_tag:
                    lines.append(f"  - {clean_tag}")
        else:
            clean_tag = _slugify(str(tags), max_length=30)
            if clean_tag:
                lines.append(f"tags: [{clean_tag}]")
    lines.append("---\n")
    if title and not text.startswith("#"):
        lines.append(f"# {title}\n")
    if url and str(url) not in text:
        lines.append(f"Kaynak: {url}\n")
    lines.append(text)
    lines.append("")

    content = "\n".join(lines).encode("utf-8")
    # Exclusive creation preserves existing captures, including dangling symlinks.
    counter = 0
    while True:
        target = inbox_dir / (filename if not counter else f"{stamp}-{slug}-{counter}.md")
        if inbox_dir.is_symlink() or not inbox_dir.resolve().is_relative_to(vault):
            raise ValueError("Invalid inbox path")
        try:
            with target.open("xb") as output:
                output.write(content)
            return target, len(content)
        except FileExistsError:
            counter += 1


COMMAND_LINE_TOKEN_WARNING = (
    "Token komut satirinda (--token) verildi: ayni bilgisayardaki diger hesaplar onu surec "
    "listesinde okuyabilir. Daha guvenli iki yol: --token-file <dosya> (dosya yoksa guclu bir "
    "token ile olusturulur) veya BEYIN_INGEST_TOKEN ortam degiskeni")


def _placeholder_key(token: str) -> str:
    """Letters and digits only, without accents, in lower case: 'ÇOK-Gizli Parolaniz' -> 'cokgizliparolaniz'."""
    folded = unicodedata.normalize("NFKD", token)
    return "".join(char for char in folded if char.isascii() and char.isalnum()).lower()


def _unsendable(char: str) -> bool:
    # A header line ends at CR or LF, so a line break never arrives. A character above U+00FF
    # (s, g, i and I in their Turkish forms) has no one-byte form: browsers, Python and Android
    # clients refuse to send it, and on 3.25.0 it authenticated from no client at all. Refusing
    # these at start therefore breaks no setup that worked; everything else that authenticated
    # on 3.25.0 still does.
    return char in "\r\n" or ord(char) > 0xFF


def _bearer_forms(token: str) -> tuple[bytes, ...]:
    """Wire bytes of a valid Authorization header. Browsers and Python clients send a Latin-1
    letter (u, o, c in their Turkish forms) as one byte, curl and Termux send its UTF-8 bytes."""
    forms = [b"Bearer " + token.encode("utf-8", "surrogatepass")]
    try:
        forms.append(b"Bearer " + token.encode("latin-1"))
    except UnicodeEncodeError:
        pass
    return tuple(forms)


def token_problem(token: str, loopback: bool) -> str | None:
    """Why a Bearer token cannot be used, or None. The message never repeats the token.

    Only a token that could never authenticate, or a known one on a network bind, is refused;
    weaker setups that started on earlier releases get a warning from token_warnings()."""
    if any(_unsendable(char) for char in token):
        return ("Ingest token'i HTTP basliginda tasinamayan bir karakter iceriyor (Turkce s, g, i "
                "harflerinin ozel bicimleri veya satir sonu): tarayici, Python ve Android istemcileri "
                "onu gonderemez. Guclu bir token icin --token-file <dosya> verin, dosya yoksa olusturulur")
    if loopback:
        return None
    key = _placeholder_key(token)
    if key in PLACEHOLDER_WHOLE_TOKENS or any(placeholder in key for placeholder in PLACEHOLDER_TOKENS):
        # A value printed in the docs is known to everyone: on a network bind it is no token.
        return ("Yerel ag modunda belgelerdeki ornek token kullanilamaz. Guclu bir token icin "
                "--token-file <dosya> verin, dosya yoksa olusturulur")
    return None


def token_warnings(token: str | None, loopback: bool) -> list[str]:
    """Start-up warnings for a token that works but is weaker than it should be.
    The messages never repeat the token."""
    if not token:
        return []
    warnings = []
    if getattr(token, "on_command_line", False):
        warnings.append(COMMAND_LINE_TOKEN_WARNING)
    if " " in token:
        warnings.append("Token bosluk iceriyor: bazi telefon istemcileri basliktaki boslugu kirpar ve "
                        "dogrulama basarisiz olur; bosluksuz bir token onerilir")
    if any(char < " " or "\x7f" <= char <= "\x9f" for char in token):
        warnings.append("Token kontrol karakteri (ornegin sekme) iceriyor: cogu telefon istemcisi ve "
                        "tarayici onu gonderemez; yalniz harf, rakam ve isaretlerden olusan bir token onerilir")
    if any(char > "\x9f" for char in token):
        warnings.append("Token ASCII disi harf (ornegin u, o, c harflerinin Turkce bicimleri) iceriyor: tarayici, "
                        "Python ve curl istemcileri onu gonderir, ama bazi telefon uygulamalari (Android, OkHttp) "
                        "gonderemez; yalniz ASCII harf, rakam ve isaretlerden olusan bir token onerilir")
    if not loopback and (len(token) < MIN_LAN_TOKEN_LENGTH or len(set(token)) < MIN_LAN_TOKEN_DISTINCT):
        warnings.append(f"Yerel ag modunda token kisa veya tahmin edilebilir; en az {MIN_LAN_TOKEN_LENGTH} "
                        "karakterlik rastgele bir token onerilir. Hatali denemeler adres basina sinirli, ama "
                        "ayni agdaki bir cihaz zamanla tahmin edebilir. Guclu bir token icin --token-file "
                        "<dosya> verin, dosya yoksa olusturulur")
    return warnings


class IngestHandler(BaseHTTPRequestHandler):
    vault: Path
    token: str | None = None
    auth_failures: dict | None = None
    auth_lock = threading.Lock()

    def _auth_locked(self, client: str) -> bool:
        if self.auth_failures is None:
            return False
        with self.auth_lock:
            entry = self.auth_failures.get(client)
            return bool(entry and entry[2] > _now())

    def _record_auth(self, client: str, failed: bool):
        failures = self.auth_failures
        if failures is None:
            return
        now = _now()
        with self.auth_lock:
            if not failed:
                failures.pop(client, None)
                return
            count, started, locked_until = failures.pop(client, (0, now, 0.0))
            if now - started > AUTH_FAILURE_WINDOW:
                count, started = 0, now
            count += 1
            if count >= AUTH_FAILURE_LIMIT:
                locked_until = now + AUTH_LOCKOUT_SECONDS
            failures[client] = (count, started, locked_until)
            if len(failures) > AUTH_TRACKED_CLIENTS:
                for key, (_, first, until) in list(failures.items()):
                    if until <= now and now - first > AUTH_FAILURE_WINDOW:
                        del failures[key]
                while len(failures) > AUTH_TRACKED_CLIENTS:
                    del failures[next(iter(failures))]

    def setup(self):
        super().setup()
        self.connection.settimeout(READ_TIMEOUT_SECONDS)
        self.connection_started = time.monotonic()
        self.read_deadline = self.connection_started + HEADER_DEADLINE_SECONDS
        # Drop the makefile() reader so its socket reference does not keep the
        # descriptor open after close; read through the deadline-aware reader.
        self.rfile.close()
        self.rfile = io.BufferedReader(_DeadlineSocketReader(self.connection, self))

    def parse_request(self):
        parsed = super().parse_request()
        if not parsed:
            return parsed
        headers_received = getattr(self.server, "headers_received", None)
        if headers_received is not None and not headers_received(self.request):
            # The server already closed this slow connection to make room.
            self.close_connection = True
            return False
        if hasattr(self, "connection_started"):
            # Headers are in; the body may use the rest of the request budget.
            self.read_deadline = self.connection_started + REQUEST_DEADLINE_SECONDS
        return parsed

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, socket.timeout):
            pass

    def _send_json(self, status_code: int, data: dict):
        try:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if self.token:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            if getattr(self, "close_connection", False):
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _browser_write_forbidden(self):
        # Native local captures carry no Origin. Browser sites cannot write to a
        # tokenless loopback listener, including sandboxed origins ("null").
        return not self.token and (self.headers.get("Origin") is not None or
                                   self.headers.get("Sec-Fetch-Site", "").lower() == "cross-site")

    def do_OPTIONS(self):
        if self._browser_write_forbidden():
            self._send_json(403, {"error": "cross_origin_forbidden"})
            return
        self.send_response(204)
        if self.token:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        if path in ("", "/health", "/durum"):
            self._send_json(200, {
                "status": "ok",
                "service": "beyin-ingest-server",
                "version": "1.0.0",
                "inbox": "ready"
            })
        else:
            # Strictly reject all other GET requests: no vault browsing allowed!
            self._send_json(404, {"error": "not_found", "message": "Only health and ingest endpoints are exposed."})

    def do_POST(self):
        if self._browser_write_forbidden():
            self._send_json(403, {"error": "cross_origin_forbidden"})
            return
        path = self.path.split("?")[0].rstrip("/")
        if path not in ("/ingest", "/yakala"):
            self._send_json(404, {"error": "not_found", "message": "Endpoint must be /ingest or /yakala"})
            return

        # Check authentication using constant-time comparison
        if self.token:
            client = str(self.client_address[0]) if self.client_address else ""
            if self._auth_locked(client):
                self.close_connection = True
                self._send_json(429, {"error": "too_many_attempts",
                                      "message": "Too many failed Bearer token attempts; try again later"})
                return
            auth_header = self.headers.get("Authorization")
            # http.server reads header bytes as Latin-1: compare the bytes that were on the wire,
            # with every form a client may send them in. Each form is compared, none is skipped.
            presented = (auth_header or "").encode("latin-1", "replace")
            token_valid = False
            for expected in _bearer_forms(self.token):
                token_valid = hmac.compare_digest(presented, expected) or token_valid
            if auth_header is not None:
                self._record_auth(client, failed=not token_valid)
            if not token_valid:
                if auth_header is not None:
                    sys.stderr.write(f"[ingest-server] {client} gecersiz token reddedildi\n")
                self.close_connection = True
                self._send_json(401, {"error": "unauthorized", "message": "Invalid or missing Bearer token"})
                return

        # Read and bound request body
        cl_header = self.headers.get("Content-Length")
        if cl_header is None:
            self.close_connection = True
            self._send_json(411, {"error": "length_required", "message": "Content-Length header required"})
            return

        try:
            length = int(cl_header)
        except ValueError:
            self.close_connection = True
            self._send_json(400, {"error": "bad_request", "message": "Invalid Content-Length"})
            return

        if length < 0:
            self.close_connection = True
            self._send_json(400, {"error": "bad_request", "message": "Negative Content-Length"})
            return
        if length > MAX_PAYLOAD_BYTES:
            self.close_connection = True
            self._send_json(413, {"error": "payload_too_large", "message": "Payload exceeds 1MB limit"})
            return

        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("Incomplete request body")
            body = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            self.close_connection = True
            self._send_json(400, {"error": "bad_request", "message": "Invalid UTF-8 payload"})
            return
        except (ValueError, OSError) as exc:
            self.close_connection = True
            self._send_json(400, {"error": "bad_request", "message": str(exc)})
            return

        media_type = self.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if media_type == "application/json":
            try:
                data = json.loads(body)
            except (ValueError, RecursionError):
                self.close_connection = True
                self._send_json(400, {"error": "invalid_json", "message": "Malformed JSON payload"})
                return
        elif body.lstrip().startswith("{"):
            # Only JSON objects use structured fields without a JSON header.
            try:
                data = json.loads(body)
            except (ValueError, RecursionError):
                data = body
        else:
            data = body

        if not isinstance(data, (dict, str)):
            self._send_json(400, {"error": "invalid_payload"})
            return
        try:
            target_path, nbytes = save_capture(self.vault, data)
            rel = target_path.resolve().relative_to(self.vault.resolve()).as_posix()
            self._send_json(201, {
                "status": "accepted",
                "file": rel,
                "bytes": nbytes,
                "message": "Kayit basariyla gelen kutusuna eklendi."
            })
        except ValueError as exc:
            self._send_json(400, {"error": "bad_request", "message": str(exc)})
        except Exception:
            self._send_json(500, {"error": "write_failed", "message": "Capture could not be saved"})

    def log_message(self, format, *args):
        # Quiet stderr logging
        sys.stderr.write(f"[ingest-server] {self.address_string()} request completed\n")


# A single read may wait this long; the deadlines below bound the whole request.
READ_TIMEOUT_SECONDS = 5.0
# Request line and headers must arrive within this time of the connection,
# before the Bearer token is even known.
HEADER_DEADLINE_SECONDS = 5.0
# Absolute limit for one connection, body included.
REQUEST_DEADLINE_SECONDS = 30.0


def _default_connection_cap() -> int:
    """Connection cap that stays below the process descriptor limit.

    Evicted sockets may stay open for a moment while their thread exits (a
    quarter of the cap at most), and the server needs a few descriptors of its
    own for the capture files.
    """
    try:
        import resource
        soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
        if soft == resource.RLIM_INFINITY or soft <= 0:
            return 256
    except (ImportError, AttributeError, OSError, ValueError):
        return 128
    return max(16, min(256, (soft - 64) * 4 // 5))


MAX_CONNECTIONS = _default_connection_cap()
# Applies to remote peers only: every local client shares the loopback address.
MAX_CONNECTIONS_PER_ADDRESS = 8
_HEADER_END = re.compile(rb"\r?\n\r?\n")
_BUSY_BODY = b'{"error": "busy", "message": "Sunucu mesgul, birazdan tekrar deneyin."}'
_BUSY_RESPONSE = (b"HTTP/1.0 503 Service Unavailable\r\n"
                  b"Content-Type: application/json; charset=utf-8\r\n"
                  b"Content-Length: " + str(len(_BUSY_BODY)).encode("ascii") + b"\r\n"
                  b"Retry-After: 5\r\nConnection: close\r\n\r\n" + _BUSY_BODY)


class _DeadlineSocketReader(io.RawIOBase):
    """Socket reader where every recv also honours the handler's absolute deadline.

    A plain socket timeout bounds each recv, so a client sending one byte at a
    time could keep a request open forever.
    """

    def __init__(self, sock: socket.socket, handler: "IngestHandler"):
        super().__init__()
        self._sock = sock
        self._handler = handler
        self._tail = b""
        self._header_end_seen = False

    def readable(self):
        return True

    def readinto(self, buffer):
        remaining = self._handler.read_deadline - time.monotonic()
        if remaining <= 0:
            raise socket.timeout("request deadline exceeded")
        self._sock.settimeout(min(READ_TIMEOUT_SECONDS, remaining))
        try:
            count = self._sock.recv_into(buffer)
        finally:
            try:
                self._sock.settimeout(READ_TIMEOUT_SECONDS)
            except OSError:
                pass
        if not self._header_end_seen and count:
            # Keep three bytes so a terminator split across reads is still found.
            seen = self._tail + bytes(memoryview(buffer)[:count])
            self._tail = seen[-3:]
            if _HEADER_END.search(seen):
                self._header_end_seen = True
                headers_received = getattr(self._handler.server, "headers_received", None)
                if headers_received is not None:
                    headers_received(self._sock)
        return count


class IngestServer(ThreadingHTTPServer):
    """Threading HTTP server with platform-safe address reuse.

    On POSIX, allow_reuse_address allows fast restart without waiting for
    TIME_WAIT sockets to clear. On Windows (nt/cygwin), SO_REUSEADDR permits
    multiple listeners to bind the exact same port simultaneously, so address
    reuse is disabled there (see socket.create_server() in Python stdlib).

    Open connections are capped in total and per remote address. At the cap
    the oldest connection that has not finished its headers is closed to make
    room. A real client sends its whole header block at once, so a connection
    whose header block has arrived (read by its thread or still buffered) is
    never chosen; a slow client never gets there. Only when no such connection
    exists does the newcomer get a short 503 instead of a thread.
    """
    allow_reuse_address = os.name not in ("nt", "cygwin")
    # Slow clients that reconnect when cut keep arriving; a deeper accept queue
    # keeps a real client's connect from being refused while they are processed.
    request_queue_size = 64

    def __init__(self, *args, **kwargs):
        self._slot_lock = threading.Lock()
        # Open connections in arrival order: request socket -> [address key, headers done].
        self._slots: dict[socket.socket, list] = {}
        self._open_by_address: dict[str, int] = {}
        # Evicted sockets whose thread has not closed them yet.
        self._evicted: set[socket.socket] = set()
        super().__init__(*args, **kwargs)

    @staticmethod
    def _address_key(client_address) -> str:
        if isinstance(client_address, tuple) and client_address:
            return str(client_address[0])
        return str(client_address)

    @staticmethod
    def _per_address_limited(key: str) -> bool:
        try:
            address = ipaddress.ip_address(key.partition("%")[0])
        except ValueError:
            return True
        mapped = getattr(address, "ipv4_mapped", None)
        return not (mapped or address).is_loopback

    @staticmethod
    def _headers_buffered(request) -> bool:
        """True when a whole header block already waits in the kernel buffer."""
        try:
            # A duplicate in non-blocking mode peeks without waiting; the handler
            # sets the same non-blocking mode on the shared socket for its timeout.
            peek = request.dup()
        except OSError:
            return False
        try:
            peek.settimeout(0)
            head = peek.recv(16384, socket.MSG_PEEK)
        except OSError:
            return False
        finally:
            peek.close()
        return _HEADER_END.search(head) is not None

    def _pick_victim(self, key: str | None):
        for sock, slot in self._slots.items():
            if slot[1] or (key is not None and slot[0] != key):
                continue
            if self._headers_buffered(sock):
                # A complete request waiting for its thread: not a slow client.
                slot[1] = True
                continue
            return sock
        return None

    def _claim_slot(self, request, key: str) -> bool:
        with self._slot_lock:
            address_full = (self._per_address_limited(key) and
                            self._open_by_address.get(key, 0) >= MAX_CONNECTIONS_PER_ADDRESS)
            if address_full or len(self._slots) >= MAX_CONNECTIONS:
                victim = None
                if len(self._evicted) < max(4, MAX_CONNECTIONS // 4):
                    victim = self._pick_victim(key if address_full else None)
                if victim is None:
                    return False
                self._forget(victim)
                self._evicted.add(victim)
                try:
                    # Under the lock: the victim's thread cannot have closed it yet.
                    victim.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            self._slots[request] = [key, False]
            self._open_by_address[key] = self._open_by_address.get(key, 0) + 1
            return True

    def _forget(self, request) -> bool:
        slot = self._slots.pop(request, None)
        if slot is None:
            return False
        left = self._open_by_address.get(slot[0], 0) - 1
        if left > 0:
            self._open_by_address[slot[0]] = left
        else:
            self._open_by_address.pop(slot[0], None)
        return True

    def headers_received(self, request) -> bool:
        """Mark a connection as past its headers; False if it was already evicted."""
        with self._slot_lock:
            slot = self._slots.get(request)
            if slot is None:
                return request not in self._evicted
            slot[1] = True
            return True

    def process_request(self, request, client_address):
        if not self._claim_slot(request, self._address_key(client_address)):
            try:
                # A fresh socket's send buffer is empty: this never blocks the accept loop.
                request.setblocking(False)
                request.send(_BUSY_RESPONSE)
                request.shutdown(socket.SHUT_WR)
                # Read what already arrived so the close does not reset the reply away.
                request.recv(65536)
            except OSError:
                pass
            self.close_request(request)
            return
        super().process_request(request, client_address)

    def shutdown_request(self, request):
        # Also reached when starting the thread fails.
        with self._slot_lock:
            if not self._forget(request):
                self._evicted.discard(request)
        super().shutdown_request(request)


def create_server(vault: Path, host: str = "127.0.0.1", port: int = 8484, token: str | None = None) -> ThreadingHTTPServer:
    token = token or os.environ.get("BEYIN_INGEST_TOKEN")

    class BoundHandler(IngestHandler):
        pass

    BoundHandler.vault = Path(vault).resolve()
    BoundHandler.token = token
    loopback = host in LOOPBACK_HOSTS
    if not loopback and not token:
        raise ValueError("Non-loopback ingest requires a Bearer token")
    if token:
        problem = token_problem(token, loopback)
        if problem:
            raise ValueError(problem)
        BoundHandler.auth_failures = {}
        BoundHandler.auth_lock = threading.Lock()
    return IngestServer((host, port), BoundHandler)


def run_server(vault: Path, host: str = "127.0.0.1", port: int = 8484, token: str | None = None):
    server = create_server(vault, host=host, port=port, token=token)
    auth_msg = " (Bearer token aktif)" if (token or os.environ.get("BEYIN_INGEST_TOKEN")) else " (Token korumasi yok - yerel ag)"
    warnings = token_warnings(server.RequestHandlerClass.token, host in LOOPBACK_HOSTS)
    for warning in warnings:
        sys.stderr.write(f"[ingest-server] Uyari: {warning}\n")
    sys.stderr.flush()
    print("=== İkinci Beyin Ingest Sunucusu Başlatıldı ===")
    print(f"Adres: http://{host}:{port}/ingest{auth_msg}")
    print(f"Kasa: {vault}")
    print("Gelen kutusu: hazir")
    for warning in warnings:
        print(f"Uyari: {warning}")
    print("Durdurmak için: Ctrl+C")
    # A launch entry writes stdout to a log file: show the banner before serving, not at exit.
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nSunucu kapatıldı.")
    finally:
        server.server_close()


if __name__ == "__main__":
    vault_path = Path.cwd()
    port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 8484
    run_server(vault_path, port=port)
