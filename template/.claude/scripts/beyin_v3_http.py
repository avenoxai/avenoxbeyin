"""The bounded HTTP server under the web view and the ingest server: one request per connection.

The serving thread reads request lines and headers itself, without blocking, and starts a handler
thread only for a complete header block: slow or idle clients never hold a thread. Connections are
capped in total and per remote address. At a cap the oldest connection still sending its headers is
closed to make room; a request that already has its thread is never cut for a newcomer.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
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
# Same choice as socketserver: poll() has no descriptor ceiling; Windows has select() only.
_Selector = getattr(selectors, "PollSelector", selectors.SelectSelector)


def connection_cap() -> int:
    """Stay below the process descriptor limit, with room for the server's own files and closing sockets."""
    try:
        import resource
        soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
        if soft == resource.RLIM_INFINITY or soft <= 0:
            return 256
    except (ImportError, AttributeError, OSError, ValueError):
        return 128
    return max(16, min(256, (soft - 64) * 4 // 5))


class _Connection(io.RawIOBase):
    """One client: what the serving thread read of it, then the socket, all under one deadline.

    A plain socket timeout bounds each recv, so a client sending one byte at a time could keep a
    request open forever; here every recv gets only the time that is left."""

    def __init__(self, sock, address, key, header_seconds, request_seconds):
        self.sock, self.address, self.key = sock, address, key
        accepted = time.monotonic()
        self.deadline = accepted + header_seconds
        self.request_deadline = accepted + request_seconds
        self.buffer = bytearray()

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.buffer:
            count = min(len(buffer), len(self.buffer))
            buffer[:count] = self.buffer[:count]
            del self.buffer[:count]
            return count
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
    # On Windows SO_REUSEADDR lets a second listener bind a port that is already in use.
    allow_reuse_address = os.name != "nt" and sys.platform != "cygwin"
    request_queue_size = 64  # a page load's burst never overflows the listen backlog

    def __init__(self, address, handler, max_connections, per_address=None):
        self.max_connections = max_connections
        self.per_address = per_address or max_connections
        self._lock = threading.Lock()
        self._slots = {}  # every open connection: socket -> _Connection
        self._pending = {}  # those still sending headers, oldest first; serving thread only
        self._selector = None
        self._stop = False
        self._done = threading.Event()
        super().__init__(address, handler)

    def deadlines(self):
        """Seconds from accept until the headers, and until the whole request, must be in."""
        raise NotImplementedError

    def server_bind(self):
        # HTTPServer.server_bind asks getfqdn(), a DNS lookup that can stall startup.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    @staticmethod
    def _address_key(address):
        return address[0]

    @staticmethod
    def _per_address_limited(key):
        return not key.startswith("127.")  # IPv4 only; every local client shares the loopback address

    def _open_from(self, key):
        return sum(conn.key == key for conn in self._slots.values()) if self._per_address_limited(key) else 0

    def has_spare_room(self, address):
        """At most half of each cap is in use; the other half is kept for new clients."""
        with self._lock:
            return (len(self._slots) <= self.max_connections // 2
                    and self._open_from(self._address_key(address)) <= self.per_address // 2)

    def process_request(self, request, client_address):
        """Admit a new connection through the caps; its headers are read without a thread."""
        key = self._address_key(client_address)
        while True:
            with self._lock:
                address_full = self._open_from(key) >= self.per_address
                if not address_full and len(self._slots) < self.max_connections:
                    conn = self._slots[request] = _Connection(request, client_address, key, *self.deadlines())
                    break
            oldest = next((c for c in self._pending.values() if not address_full or c.key == key), None)
            if oldest is None:
                self._refuse(request, "503 Service Unavailable", "busy", "Sunucu mesgul, birazdan tekrar deneyin.",
                             "Retry-After: 5\r\n")
                return
            self._advance(oldest, last=True)
        request.setblocking(False)
        self._selector.register(request, selectors.EVENT_READ, conn)
        self._pending[request] = conn

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        except OSError:
            pass  # may run in the serving thread: one connection's failure never ends the loop
        finally:
            with self._lock:
                self._slots.pop(request, None)

    def _refuse(self, request, status, error, message, extra=""):
        body = f'{{"error": "{error}", "message": "{message}"}}'
        head = "".join(f"{name}: {value}\r\n" for name, value in self.RequestHandlerClass.response_headers)
        try:
            # A fresh socket's send buffer is empty: this never blocks the serving thread.
            request.setblocking(False)
            request.send(f"HTTP/1.0 {status}\r\nContent-Type: application/json; charset=utf-8\r\n"
                         f"Content-Length: {len(body)}\r\n{extra}{head}Connection: close\r\n\r\n{body}".encode("ascii"))
            request.shutdown(socket.SHUT_WR)
            request.recv(65536)  # read what already arrived so the close does not reset the reply away
        except OSError:
            pass
        self.shutdown_request(request)

    def serve_forever(self, poll_interval=0.5):
        self._done.clear()
        try:
            with _Selector() as self._selector:
                self._selector.register(self, selectors.EVENT_READ)
                while not self._stop:
                    timeout = poll_interval
                    if self._pending:
                        first = min(conn.deadline for conn in self._pending.values())
                        timeout = max(0, min(timeout, first - time.monotonic()))
                    for key, _ in self._selector.select(timeout):
                        if self._stop:
                            break
                        if key.data is None:
                            self._handle_request_noblock()  # as socketserver: get_request, process_request
                        elif key.data.sock in self._pending:  # not closed for a newcomer in this round
                            self._advance(key.data)
                    now = time.monotonic()
                    for conn in [c for c in self._pending.values() if c.deadline <= now]:
                        self._advance(conn, last=True)
        finally:
            for request in self._pending:
                self.shutdown_request(request)
            self._pending.clear()
            self._stop = False
            self._done.set()

    def shutdown(self):
        self._stop = True
        self._done.wait()

    def _read_headers(self, conn):
        """Read what has arrived; True once the header block is complete."""
        chunk = conn.sock.recv(MAX_HEADER_BYTES - len(conn.buffer))
        if not chunk:
            raise ConnectionError("closed before the headers were complete")
        start = max(0, len(conn.buffer) - 3)
        conn.buffer += chunk
        return _HEADER_END.search(conn.buffer, start) is not None

    def _advance(self, conn, last=False):
        """Give a complete request its thread; an incomplete one waits, or ends if this was its last chance."""
        complete = False
        try:
            complete = self._read_headers(conn)
        except (BlockingIOError, InterruptedError):
            pass
        except Exception:  # this thread serves everyone: the failure ends this connection only
            last = True
        too_large = not complete and len(conn.buffer) >= MAX_HEADER_BYTES
        if not (complete or too_large or last):
            return
        self._selector.unregister(conn.sock)
        del self._pending[conn.sock]
        if too_large:
            self._refuse(conn.sock, "431 Request Header Fields Too Large", "headers_too_large",
                         "Istek basliklari cok buyuk.")
            return
        if complete:
            try:
                super().process_request(conn.sock, conn.address)
                return
            except Exception:  # no thread could be started
                self.handle_error(conn.sock, conn.address)
        self.shutdown_request(conn.sock)

    def connection(self, request):
        with self._lock:
            return self._slots[request]


class BodyError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class LocalHandler(BaseHTTPRequestHandler):
    """HTTP/1.0: every response ends its connection. `timeout` bounds one read or write."""
    timeout = 10
    response_headers = (("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"))

    def setup(self):
        super().setup()
        self.reader = self.server.connection(self.request)
        # Drop the makefile() reader, whose socket reference would keep the descriptor open after close.
        self.rfile.close()
        self.rfile = io.BufferedReader(self.reader)

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, TimeoutError):
            pass

    def parse_request(self):
        if not super().parse_request():
            return False
        self.reader.deadline = self.reader.request_deadline  # the headers are in; now the body's budget
        return True

    def read_body(self, limit):
        """The body; one plain Content-Length must announce its size, else BodyError before any of it is read."""
        sizes = self.headers.get_all("Content-Length") or []
        if not sizes:
            raise BodyError(411, "Content-Length header required")
        size = sizes[0].strip(" \t")
        if len(sizes) > 1 or "Transfer-Encoding" in self.headers or not re.fullmatch("[0-9]+", size):
            raise BodyError(400, ("Negative" if size.startswith("-") else "Invalid") + " Content-Length")
        size = size.lstrip("0") or "0"
        if len(size) > 9 or int(size) > limit:  # int() refuses thousands of digits with another error
            raise BodyError(413, f"Payload exceeds {limit // 1024} KB")
        body = self.rfile.read(int(size))
        if len(body) != int(size):
            raise BodyError(400, "Incomplete request body")
        return body

    def end_headers(self):
        for name, value in self.response_headers:
            self.send_header(name, value)
        super().end_headers()
