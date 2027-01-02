"""Append-only mobile captures. Never serve vault files over HTTP."""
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

from beyin_v3_http import BodyError, LocalHandler, LocalHTTPServer, connection_cap

MAX_PAYLOAD_BYTES = 1024 * 1024  # 1 MB
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
MIN_LAN_TOKEN_LENGTH = 24  # a LAN or tailnet bind is guarded by the token alone
MIN_LAN_TOKEN_DISTINCT = 8
# Public examples in old documentation.
PLACEHOLDER_TOKENS = ("cokgizliparolaniz",)
PLACEHOLDER_WHOLE_TOKENS = ("token",)
AUTH_FAILURE_LIMIT = 5  # presented and wrong, per client address
AUTH_FAILURE_WINDOW = 60.0
AUTH_LOCKOUT_SECONDS = 300.0
AUTH_TRACKED_CLIENTS = 1024
_now = time.monotonic
INBOX_CANDIDATES = ("000-Inbox", "📥 000-Inbox", "Inbox", "inbox", "Gelen Kutusu")


def _find_inbox_dir(vault: Path) -> Path:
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


_HEADING_RE = re.compile(r'#{1,6}(?:[ \t]|$)')
# Cover every boundary recognized by str.splitlines() in the frontmatter reader.
_LINE_BREAKS_RE = re.compile('[\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]+')


def _clean_yaml_str(value: str) -> str:
    text = _LINE_BREAKS_RE.sub(' ', str(value or '')).strip()
    return json.dumps(text, ensure_ascii=False)


def _slugify(text: str, max_length: int = 40) -> str:
    # NFKD splits the mark off ş, ç, ğ, ö, ü and İ; ı has none, so it is mapped by hand.
    text = unicodedata.normalize('NFKD', text).replace('ı', 'i')
    text = re.sub(r'[^\w\s-]', '', text).strip().lower()
    text = re.sub(r'[-\s]+', '-', text)
    return text[:max_length].strip('-') or 'not'


def _clean_tag(value) -> str:
    """Keep nested tags and remove YAML syntax."""
    text = re.sub(r'\s+', '-', unicodedata.normalize('NFC', "" if value is None else str(value)).strip())
    parts = [part.strip('-') for part in re.sub(r'[^\w/-]', '', text).split('/')]
    return '/'.join(part for part in parts if part)[:100].strip('-/')


def save_capture(vault: Path, data: dict | str, now: datetime | None = None) -> tuple[Path, int]:
    from beyin_v3 import _naming_lines
    vault = Path(vault).resolve()
    inbox_dir = _find_inbox_dir(vault)
    now = now or datetime.now(timezone.utc)
    # A person reads the file name: the local day (#149). created_at below keeps the exact instant.
    stamp = (now.astimezone() if now.tzinfo else now).strftime("%Y%m%d-%H%M%S")

    if isinstance(data, str):
        data = {"text": data}
    # JSON null from an empty Shortcuts field is blank. Keep numbers and booleans.
    text = "" if data.get("text") is None else str(data["text"]).strip()
    title = "" if data.get("title") is None else str(data["title"]).strip()
    if title:
        title = _LINE_BREAKS_RE.sub(" ", title)
        heading = _HEADING_RE.match(text)
    else:
        title = next(_naming_lines(text), None) or (text.splitlines()[0] if text else "Mobil Not")
        title = title[:60]
        heading = _HEADING_RE.match(title)
        if heading:
            title = title[heading.end():].strip()
    url = str(data.get("url") or "").strip()
    tags = data.get("tags") or ["mobil", "yakalama"]
    source = str(data.get("source") or "").strip() or "mobile-ingest"
    stem = f"{stamp}-{_slugify(title)}"

    # Trust markers precede all client-supplied fields.
    lines = ["---", "untrusted: true", "trust: untrusted",
             f"created_at: {now.isoformat()}", f"source: {_clean_yaml_str(source)}"]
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
    if title and not heading:
        lines.append(f"# {title}\n")
    if url and str(url) not in text:
        lines.append(f"Kaynak: {url}\n")
    lines.extend((text, ""))
    # A shortcut that names its field `not` or `metin` is answered 201: what it sent must be in the note.
    lines.extend(f"{key}: {value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}\n"
                 for key, value in data.items()
                 if key not in ("text", "title", "url", "tags", "source") and str("" if value is None else value).strip())
    content = "\n".join(lines).encode("utf-8")
    # Exclusive creation preserves existing captures, including dangling symlinks.
    counter = 0
    while True:
        target = inbox_dir / (f"{stem}-{counter}.md" if counter else f"{stem}.md")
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


def token_problem(token: str, loopback: bool) -> str | None:
    """Reject unsendable headers and public examples. Never echo the token.
    Browsers, Python and Android clients refuse to send a character above U+00FF."""
    if any(char in "\r\n" or ord(char) > 255 for char in token):
        return ("Ingest token'i HTTP basliginda tasinamayan bir karakter iceriyor (Turkce s, g, i "
                "harflerinin ozel bicimleri veya satir sonu): tarayici, Python ve Android istemcileri "
                "onu gonderemez. Guclu bir token icin --token-file <dosya> verin, dosya yoksa olusturulur")
    if loopback:
        return None
    folded = unicodedata.normalize("NFKD", token)
    key = "".join(c for c in folded if c.isascii() and c.isalnum()).lower()
    if key in PLACEHOLDER_WHOLE_TOKENS or any(placeholder in key for placeholder in PLACEHOLDER_TOKENS):
        return ("Yerel ag modunda belgelerdeki ornek token kullanilamaz. Guclu bir token icin "
                "--token-file <dosya> verin, dosya yoksa olusturulur")
    return None


def token_warnings(token: str | None, loopback: bool) -> list[str]:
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
        super().handle()
        # Drain early refusals only with spare capacity, so closing won't reset the reply.
        if not self._refused_early or not self.server.has_spare_room(self.client_address):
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
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _error(self, status, error, message):
        self._send_json(status, {"error": error, "message": message})

    def _browser_write_forbidden(self):
        # Native local captures carry no Origin. Reject even a sandboxed "null" origin.
        return not self.token and (self.headers.get("Origin") is not None or
                                   self.headers.get("Sec-Fetch-Site", "").lower() == "cross-site")

    def do_OPTIONS(self):
        if self._browser_write_forbidden():
            return self._send_json(403, {"error": "cross_origin_forbidden"})
        self.send_response(204)
        if self.token:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def do_GET(self):
        if self.path.partition("?")[0].rstrip("/") in ("", "/health", "/durum"):
            self._send_json(200, dict(status="ok", service="beyin-ingest-server",
                                      version="1.0.0", inbox="ready"))
        else:
            self._error(404, "not_found", "Only health and ingest endpoints are exposed.")

    def do_POST(self):
        self._refused_early = True
        if self._browser_write_forbidden():
            return self._send_json(403, {"error": "cross_origin_forbidden"})
        if self.path.partition("?")[0].rstrip("/") not in ("/ingest", "/yakala"):
            return self._error(404, "not_found", "Endpoint must be /ingest or /yakala")

        if self.token:
            client = str(self.client_address[0]) if self.client_address else ""
            if self._auth_locked(client):
                return self._error(429, "too_many_attempts",
                                   "Too many failed Bearer token attempts; try again later")
            header = self.headers.get("Authorization")
            presented = (header or "").encode("latin-1", "replace")
            # Browsers and Python send a Latin-1 letter as one byte, curl and Termux as UTF-8. create_server
            # requires Latin-1. Compare both wire encodings even on a match.
            expected = "Bearer " + self.token
            valid = hmac.compare_digest(presented, expected.encode("utf-8"))
            valid = hmac.compare_digest(presented, expected.encode("latin-1")) or valid
            if header is not None:
                self._record_auth(client, failed=not valid)
                if not valid:
                    sys.stderr.write(f"[ingest-server] {client} gecersiz token reddedildi\n")
            if not valid:
                return self._error(401, "unauthorized", "Invalid or missing Bearer token")

        try:
            raw = self.read_body(MAX_PAYLOAD_BYTES)
            self._refused_early = False
            body = raw.decode("utf-8-sig")  # Notepad and PowerShell 5 save a BOM
        except BodyError as exc:
            error = {411: "length_required", 413: "payload_too_large"}.get(exc.status, "bad_request")
            return self._error(exc.status, error, str(exc))
        except UnicodeDecodeError:
            return self._error(400, "bad_request", "Invalid UTF-8 payload")
        except OSError as exc:
            self._refused_early = False
            return self._error(400, "bad_request", str(exc))

        strict = self.headers.get("Content-Type", "").partition(";")[0].strip().lower() == "application/json"
        data = body
        if strict or body.lstrip().startswith("{"):
            try:
                data = json.loads(body)
            except (ValueError, RecursionError):
                if strict:
                    return self._error(400, "invalid_json", "Malformed JSON payload")
        if not isinstance(data, (dict, str)):
            return self._send_json(400, {"error": "invalid_payload"})
        if isinstance(data, dict) and not any(value is not None and str(value).strip() for value in (
                data.get("text"), data.get("title"), data.get("url") or None)):
            if strict:
                return self._error(400, "missing_fields", "JSON needs text, title or url")
            data = body  # plain text that happens to look like JSON
        try:
            target_path, nbytes = save_capture(self.vault, data)
            rel = target_path.resolve().relative_to(self.vault.resolve()).as_posix()
            self._send_json(201, dict(status="accepted", file=rel, bytes=nbytes,
                                      message="Kayit basariyla gelen kutusuna eklendi."))
        except ValueError as exc:
            self._error(400, "bad_request", str(exc))
        except Exception:
            self._error(500, "write_failed", "Capture could not be saved")

    def log_message(self, format, *args):
        sys.stderr.write(f"[ingest-server] {self.address_string()} request completed\n")


READ_TIMEOUT_SECONDS = 5.0
HEADER_DEADLINE_SECONDS = 5.0
REQUEST_DEADLINE_SECONDS = 30.0
REFUSED_BODY_SECONDS = 2.0
MAX_CONNECTIONS = connection_cap()
MAX_CONNECTIONS_PER_ADDRESS = 8  # remote peers only: local clients share the loopback address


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
    print("Durdurmak için: Ctrl+C", flush=True)  # a launch entry writes stdout to a log file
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
