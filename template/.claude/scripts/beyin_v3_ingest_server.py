"""Minimal, local-first HTTP ingest server for external/mobile captures.

Append-only, strictly private: accepts POST /ingest or /yakala into inbox.
Zero outbound data leakage: no vault files are ever served or read over HTTP.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hmac
import json
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time
import unicodedata

from beyin_v3_http import BodyError, LocalHandler, LocalHTTPServer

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
        if candidate_path.is_symlink() or not candidate_path.resolve().is_relative_to(vault):
            continue  # also a junction to another disk
        if candidate_path.is_dir():
            return candidate_path
    # Another name ("📥 Gelen Kutusu", "00_INBOX"): the word rule of Yakala and triage. Only a single match is certain.
    from beyin_v3_yakala_notice import _inbox_name
    named = [entry for entry in vault.iterdir() if not entry.name.startswith(".") and _inbox_name(entry.name)
             and entry.is_dir() and entry.resolve() == entry]  # a link or a junction resolves elsewhere
    if len(named) == 1:
        return named[0]
    target = vault / "000-Inbox"
    if target.is_symlink():
        raise ValueError("Inbox symlink is not allowed")
    target.mkdir(parents=True, exist_ok=True)
    return target


# An ATX heading opener. A tag line (#alisveris) has no space after the #, so it is text.
_HEADING_RE = re.compile(r'#{1,6}(?:[ \t]|$)')


def _text_title(text: str) -> tuple[str, bool]:
    """The title a capture's text gives itself, and whether the text already shows it as a heading.

    Lines of tags above it name nothing, unless the capture holds only tags.
    """
    from beyin_v3 import _naming_lines
    line = next(_naming_lines(text), text.splitlines()[0] if text else "Mobil Not")[:60]
    heading = _HEADING_RE.match(line)
    return (line[heading.end():].strip(), True) if heading else (line, False)


# Every character str.splitlines() treats as a line boundary; frontmatter readers split with it.
_LINE_BREAKS_RE = re.compile('[\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]+')


def _clean_yaml_str(value: str) -> str:
    """Sanitize strings for YAML frontmatter to prevent multiline or separator injection."""
    text = _LINE_BREAKS_RE.sub(' ', str(value or '')).strip()
    # JSON string escaping is a valid YAML quoted scalar, including backslashes.
    return json.dumps(text, ensure_ascii=False)


def _slugify(text: str, max_length: int = 40) -> str:
    # NFKD splits the mark off ş, ç, ğ, ö, ü and İ; ı has none, so it is mapped by hand.
    text = unicodedata.normalize('NFKD', text).replace('ı', 'i')
    text = re.sub(r'[^\w\s-]', '', text).strip().lower()
    text = re.sub(r'[-\s]+', '-', text)
    return text[:max_length].strip('-') or 'not'


def _clean_tag(value) -> str:
    """An Obsidian tag as the client wrote it: letters, digits, _, - and the / of a nested tag.

    Every character YAML could read as syntax is dropped; '' when nothing is left.
    """
    text = re.sub(r'\s+', '-', unicodedata.normalize('NFC', str(value)).strip())
    parts = [part.strip('-') for part in re.sub(r'[^\w/-]', '', text).split('/')]
    return '/'.join(part for part in parts if part)[:100].strip('-/')


def save_capture(vault: Path, data: dict | str, now: datetime | None = None) -> tuple[Path, int]:
    """Save an incoming capture append-only into vault inbox."""
    vault = Path(vault).resolve()
    inbox_dir = _find_inbox_dir(vault)

    now = now or datetime.now(timezone.utc)
    # A person reads the file name: the local day (#149). created_at below keeps the exact instant.
    stamp = (now.astimezone() if now.tzinfo else now).strftime("%Y%m%d-%H%M%S")

    if isinstance(data, str):
        text = data.strip()
        title, titled = _text_title(text)
        url = None
        tags = ["mobil", "yakalama"]
        source = "mobile-ingest"
    else:
        # JSON null (an empty Shortcuts field) is no text: str(None) would save the word "None".
        text = str(data.get("text") if data.get("text") is not None else "").strip()
        title = str(data.get("title") if data.get("title") is not None else "").strip()
        titled = bool(_HEADING_RE.match(text))
        if not title:
            title, titled = _text_title(text)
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
    if isinstance(tags, list):
        clean_tags = [tag for tag in map(_clean_tag, tags) if tag]
        if clean_tags:
            lines.append("tags:")
            lines.extend(f"  - {tag}" for tag in clean_tags)
    elif clean_tag := _clean_tag(tags):
        lines.append(f"tags: [{clean_tag}]")
    lines.append("---\n")
    if title and not titled:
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


class IngestHandler(LocalHandler):
    vault: Path
    token: str | None = None
    auth_failures: dict | None = None
    auth_lock = threading.Lock()
    _refused_early = False  # do_POST answered without reading the body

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

    def handle(self):
        try:
            super().handle()
            if self._refused_early:
                self._discard_body()
        except (ConnectionError, socket.timeout):
            pass

    def _discard_body(self):
        """Read what the client is still sending, so the close does not reset the reply away.

        No token is needed to get here, so a refused client lingers only while connections are plentiful."""
        if not self.server.has_spare_room(self.client_address):
            return
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.reader.deadline = time.monotonic() + REFUSED_BODY_SECONDS
            while self.rfile.read1(65536):
                pass
        except OSError:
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
        self._refused_early = True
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

        try:
            raw = self.read_body(MAX_PAYLOAD_BYTES)
            self._refused_early = False
            # A BOM (a file saved by Notepad or PowerShell 5, sent as is) is not part of the capture.
            body = raw.decode("utf-8-sig", errors="strict")
        except BodyError as exc:
            error = {411: "length_required", 413: "payload_too_large"}.get(exc.status, "bad_request")
            self._send_json(exc.status, {"error": error, "message": str(exc)})
            return
        except UnicodeDecodeError:
            self.close_connection = True
            self._send_json(400, {"error": "bad_request", "message": "Invalid UTF-8 payload"})
            return
        except OSError as exc:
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
        if isinstance(data, dict) and not any(str(data.get(key) or "").strip() for key in ("text", "title", "url")):
            # An object without a filled field that is saved would become an empty note reported as accepted.
            if media_type == "application/json":
                self._send_json(400, {"error": "missing_fields", "message": "JSON needs text, title or url"})
                return
            data = body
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
# After a refusal the unread body is discarded for at most this long before the close.
REFUSED_BODY_SECONDS = 2.0


def _default_connection_cap() -> int:
    """Connection cap that stays below the process descriptor limit.

    The server needs a few descriptors of its own (listening socket, selector,
    capture files), and the margin leaves room for sockets that are closing.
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


class IngestServer(LocalHTTPServer):
    def __init__(self, address, handler):
        super().__init__(address, handler, max_connections=MAX_CONNECTIONS, per_address=MAX_CONNECTIONS_PER_ADDRESS)

    def deadlines(self):
        return HEADER_DEADLINE_SECONDS, REQUEST_DEADLINE_SECONDS


def create_server(vault: Path, host: str = "127.0.0.1", port: int = 8484, token: str | None = None) -> IngestServer:
    token = token or os.environ.get("BEYIN_INGEST_TOKEN")

    class BoundHandler(IngestHandler):
        timeout = READ_TIMEOUT_SECONDS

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
