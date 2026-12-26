"""One HTTP/1.0 request per connection. Only complete headers get a worker."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import ipaddress
import os
import re
import selectors
import socket
import socketserver
import sys
import threading
import time

MAX_HEADER_BYTES = 64 * 1024
_HEADER_END = re.compile(rb"\r?\n\r?\n")
_Selector = getattr(selectors, "PollSelector", selectors.SelectSelector)
_COMMON = (("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"))


def _refusal(handler, status, body, extra=""):
    headers = "".join(f"{name}: {value}\r\n" for name, value in handler.response_headers)
    return (f"HTTP/1.0 {status}\r\nContent-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n{headers}{extra}Connection: close\r\n\r\n").encode() + body


class _Connection(io.RawIOBase):
    """Read buffered bytes first, then give each receive only the remaining time."""

    def __init__(self, sock, address, key, header_seconds, request_seconds):
        self.sock, self.address, self.key = sock, address, key
        started = time.monotonic()
        self.deadline = started + header_seconds
        self.request_deadline = started + request_seconds
        self.buffer = bytearray()

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.buffer:
            n = min(len(buffer), len(self.buffer))
            buffer[:n] = self.buffer[:n]
            del self.buffer[:n]
            return n
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("request deadline exceeded")
        timeout = self.sock.gettimeout()
        self.sock.settimeout(min(left, timeout))
        try:
            return self.sock.recv_into(buffer)
        finally:
            self.sock.settimeout(timeout)


class LocalHTTPServer(ThreadingHTTPServer):
    """The serving thread owns pending sockets. Workers only release their slots.

    At capacity, make room from the oldest unfinished headers. Never evict a
    worker, even if the handler is still reading the body of a capture.
    """
    allow_reuse_address = os.name != "nt" and sys.platform != "cygwin"
    request_queue_size = 64

    def __init__(self, address, handler, *, max_connections, per_address=0):
        self.max_connections, self.per_address = max_connections, per_address
        self._busy = _refusal(handler, "503 Service Unavailable",
                              b'{"error": "busy", "message": "Sunucu mesgul, birazdan tekrar deneyin."}',
                              "Retry-After: 5\r\n")
        self._large = _refusal(handler, "431 Request Header Fields Too Large",
                               b'{"error": "headers_too_large", "message": "Istek basliklari cok buyuk."}')
        self._lock = threading.Lock()
        self._slots = {}
        self._pending = {}
        self._selector = None
        self._stop = False
        self._done = threading.Event()
        super().__init__(address, handler)

    def server_bind(self):
        # The listener already has a numeric address. Skip HTTPServer's reverse DNS.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    @staticmethod
    def _address_key(address):
        return address[0]

    @staticmethod
    def _per_address_limited(key):
        address = ipaddress.ip_address(key.partition("%")[0])
        return not (getattr(address, "ipv4_mapped", None) or address).is_loopback

    def _remote_count(self, key):
        if not self._per_address_limited(key):
            return 0
        return sum(c.key == key for c in self._slots.values())

    def has_spare_room(self, address):
        """Leave half of each limit available for new clients."""
        with self._lock:
            return (len(self._slots) <= self.max_connections // 2 and
                    self._remote_count(self._address_key(address)) <= self.per_address // 2)

    def process_request(self, request, client_address):
        key = self._address_key(client_address)
        conn = _Connection(request, client_address, key, *self.deadlines())
        while True:
            with self._lock:
                address_full = self.per_address and self._remote_count(key) >= self.per_address
                if not address_full and len(self._slots) < self.max_connections:
                    self._slots[request] = conn
                    break
            oldest = next((c for c in self._pending.values() if not address_full or c.key == key), None)
            if oldest is None:
                self._refuse(request, self._busy)
                return
            # A page may already have sent its headers while waiting for the selector.
            self._advance(oldest, evict=True)
        if self._selector is None:  # handle_request() without a serving loop
            super().process_request(request, client_address)
            return
        request.setblocking(False)
        self._selector.register(request, selectors.EVENT_READ, conn)
        self._pending[request] = conn

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            with self._lock:
                self._slots.pop(request, None)

    def _refuse(self, request, response):
        try:
            request.setblocking(False)
            request.send(response)
            request.shutdown(socket.SHUT_WR)
            request.recv(65536)  # drain available bytes so the close preserves the reply
        except OSError:
            pass
        self.shutdown_request(request)

    def serve_forever(self, poll_interval=0.5):
        self._done.clear()
        try:
            with _Selector() as selector:
                self._selector = selector
                selector.register(self, selectors.EVENT_READ)
                while not self._stop:
                    timeout = poll_interval
                    if self._pending:
                        first = min(c.deadline for c in self._pending.values())
                        timeout = max(0, min(timeout, first - time.monotonic()))
                    for key, _ in selector.select(timeout):
                        if self._stop:
                            break
                        if key.data is None:
                            self._handle_request_noblock()
                        elif key.data.sock in self._pending:
                            self._advance(key.data)
                    now = time.monotonic()
                    for conn in list(self._pending.values()):
                        if now >= conn.deadline:
                            self._remove(conn)
                            self.shutdown_request(conn.sock)
                    self.service_actions()
        finally:
            self._selector = None
            for sock in self._pending:
                self.shutdown_request(sock)
            self._pending.clear()
            self._stop = False
            self._done.set()

    def shutdown(self):
        self._stop = True
        self._done.wait()

    def _remove(self, conn):
        self._selector.unregister(conn.sock)
        del self._pending[conn.sock]

    def _advance(self, conn, evict=False):
        try:
            if time.monotonic() < conn.deadline:
                self._read_headers(conn)
                if not evict:
                    return
        except Exception:  # a failed receive or thread start ends just this connection
            pass
        if conn.sock in self._pending:
            self._remove(conn)
            self.shutdown_request(conn.sock)

    def _read_headers(self, conn):
        buf = conn.buffer
        try:
            chunk = conn.sock.recv(MAX_HEADER_BYTES - len(buf))
        except (BlockingIOError, InterruptedError):
            return
        if not chunk:
            self._remove(conn)
            self.shutdown_request(conn.sock)
            return
        start = max(0, len(buf) - 3)
        buf.extend(chunk)
        if not _HEADER_END.search(buf, start):
            if len(buf) >= MAX_HEADER_BYTES:
                self._remove(conn)
                self._refuse(conn.sock, self._large)
            return
        self._remove(conn)
        try:
            super().process_request(conn.sock, conn.address)
        except Exception:
            self.shutdown_request(conn.sock)
            raise

    def connection(self, sock):
        with self._lock:
            return self._slots[sock]


class BodyError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def body_length(headers, limit):
    """Both applications accept a single explicit byte count and no transfer coding."""
    lengths = headers.get_all("Content-Length", [])
    if not lengths:
        raise BodyError(411, "Content-Length header required")
    if len(lengths) != 1 or "Transfer-Encoding" in headers:
        raise BodyError(400, "Invalid Content-Length")
    value = lengths[0].strip(" \t")
    if value.startswith("-"):
        raise BodyError(400, "Negative Content-Length")
    if not value.isascii() or not value.isdecimal():
        raise BodyError(400, "Invalid Content-Length")
    digits = value.lstrip("0") or "0"
    if len(digits) > len(str(limit)) or int(digits) > limit:
        raise BodyError(413, f"Payload exceeds {limit} bytes")
    return int(digits)


class LocalHandler(BaseHTTPRequestHandler):
    response_headers = _COMMON

    def setup(self):
        super().setup()
        self.reader = self.server.connection(self.request)
        self.rfile.close()
        self.rfile = io.BufferedReader(self.reader)

    def parse_request(self):
        if not super().parse_request():
            return False
        self.reader.deadline = self.reader.request_deadline
        return True

    def read_body(self, limit):
        size = body_length(self.headers, limit)
        body = self.rfile.read(size)
        if len(body) != size:
            raise BodyError(400, "Incomplete request body")
        return body

    def end_headers(self):
        for name, value in self.response_headers:
            self.send_header(name, value)
        super().end_headers()
